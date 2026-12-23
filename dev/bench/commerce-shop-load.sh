#!/usr/bin/env bash
# dev/bench/commerce-shop-load.sh — ONE shop under load through the real Commerce API on a DISPOSABLE stack.
#
#   flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" dev/bench/commerce-shop-load.sh <out.json> [harness args…]
#       e.g. … out.json --seconds 180 --customers 20 --staff 3 --workers 4        (the load run)
#            … out.json --seconds 600 --think 0.5                                  (the endurance pass)
#            … out.json --seconds 60 --catalogue 5000                              (lists at catalogue scale)
#
# What it makes (ci/lib.sh — removed on exit, never the standing cluster): a PostgreSQL + PostGIS cluster and a Redis
# on free ports; the production role model (python -m PE.ops.db provision); the schema installed by the migration
# credential as commerce_owner (python -m PE.commerce.scripts.db_migrate apply); a throwaway authority key registered
# for database assertions; a throwaway RS256 pair for the bearer tokens. Then dev/bench/commerce_shop_load.py starts
# the application on commerce_app (verify-only start-up, row-level security) with several uvicorn worker PROCESSES,
# drives it, and checks every invariant. The server log and the PostgreSQL log are kept beside <out.json>.
# No external call is made: no SMS, no payment rail, no Weespas (SESSION_AUTHORITY_MODE=disabled, development only;
# WEESPAS_URL names a closed local port, so a service-to-service lookup is refused at once instead of timing out).
source "$(dirname "${BASH_SOURCE[0]}")/../../ci/lib.sh"

out="${1:?usage: commerce-shop-load.sh <out.json> [harness args…]}"; shift
out="$(realpath -m "$out")"; mkdir -p "$(dirname "$out")"
pe_forbid_live_providers
py="$(pe_venv commerce)/bin/python"
[ -x "$py" ] || pe_die "no commerce virtualenv at $py — create it once with: ci/test-backend.sh commerce --collect-only"

pe_start_pg load
admin="$(pe_pg_createdb load commerce_load postgis)"
pe_start_redis load
port_pg="$PE_PG_PORT_load"
keys="$PE_TMP/keys"; mkdir -m 700 "$keys"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$keys/jwt.pem" 2>/dev/null \
  && openssl rsa -in "$keys/jwt.pem" -pubout -out "$keys/jwt.pub.pem" 2>/dev/null || pe_die "openssl key generation failed"
cd "$PE_TMP/root"
"$py" -m PE.ops.db.assertion_keys generate --bits 2048 --private "$keys/authority.pem" --public "$keys/authority.pub.pem" \
  >"$PE_REPORTS/schema.log" 2>&1 || { cat "$PE_REPORTS/schema.log" >&2; pe_die "authority key generation failed"; }
app_url="postgresql+psycopg2://commerce_app@127.0.0.1:$port_pg/commerce_load"
( env COMMERCE_ENV=development DATABASE_URL="$app_url" PE_DB_ADMIN_URL="$admin" \
      "$py" -m PE.ops.db provision --service commerce --database commerce_load \
  && env PE_DB_ADMIN_URL="$admin" "$py" -m PE.ops.db assertion-key-register --service commerce --database commerce_load \
      --profile commerce-tenant --kid load-authority --public-key "$keys/authority.pub.pem" \
  && env COMMERCE_ENV=development DATABASE_URL="$app_url" \
      COMMERCE_MIGRATION_DATABASE_URL="postgresql+psycopg2://commerce_migrator@127.0.0.1:$port_pg/commerce_load" \
      COMMERCE_MIGRATION_SET_ROLE=commerce_owner "$py" -m PE.commerce.scripts.db_migrate apply ) \
  >>"$PE_REPORTS/schema.log" 2>&1 || { tail -n 40 "$PE_REPORTS/schema.log" >&2; pe_die "commerce schema install failed"; }

port="$(pe_free_port)"
set +e
env COMMERCE_ENV=development DATABASE_SCHEMA_STARTUP=verify DATABASE_URL="$app_url" \
    COMMERCE_SWEEPER_DATABASE_URL="postgresql+psycopg2://commerce_sweeper@127.0.0.1:$port_pg/commerce_load" \
    WEESPAS_URL="http://127.0.0.1:9" SESSION_AUTHORITY_MODE=disabled REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_load/0" \
    COMMERCE_JWT_PUBLIC_KEY_PATH="$keys/jwt.pub.pem" PE_LOAD_AUTHORITY_KEY="$keys/authority.pem" \
    PE_LOAD_AUTHORITY_KID=load-authority \
    "$py" "$PE_REPO_ROOT/dev/bench/commerce_shop_load.py" --port "$port" --admin-url "$admin" --jwt-key "$keys/jwt.pem" \
      --out "$out" --server-log "${out%.json}.server.log" "$@"
rc=$?
cp "$PE_REPORTS/postgres-load.log" "${out%.json}.postgres.log" 2>/dev/null
{
  echo "command: flock \${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock} dev/bench/commerce-shop-load.sh $out $*"
  echo "cwd: $PE_REPO_ROOT"
  echo "tree: $(git -C "$PE_REPO_ROOT" rev-parse --short HEAD) + changed paths:"; git -C "$PE_REPO_ROOT" status --short | sed 's/^/  /'
  echo "database class: DISPOSABLE (PostgreSQL $PE_PG_MAJOR + PostGIS, ci/lib.sh pe_start_pg, fsync=off; application as commerce_app; disposable Redis)"
  echo "exit code: $rc"
  echo "deadlock lines in the PostgreSQL log: $(grep -c 'deadlock detected' "${out%.json}.postgres.log" 2>/dev/null)"
} > "${out%.json}.meta"
exit $rc
