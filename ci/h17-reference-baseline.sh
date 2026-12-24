#!/usr/bin/env bash
# M17 closure (2026-12-24, assignment §5) — build a REFERENCE instance of one PE database from its role model and its
# migrations on a DISPOSABLE PostgreSQL cluster (ci/lib.sh), provision its drift inspector, and GENERATE the baseline
# PROPOSAL (review status pending_review) from it. The standing databases are never touched.
#
#   flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" \
#       ci/h17-reference-baseline.sh commerce|weespas|twin OUT.json [--generated-by WHO]
#
# Then (people, never this script): the database's custodian and the independent security reviewer review it —
#   python -m PE.ops.db.drift review --baseline OUT.json --reviewer NAME --role custodian --decision approve
#   python -m PE.ops.db.drift review --baseline OUT.json --reviewer NAME --role security_reviewer --decision approve
# (docs/insar-city-digital-twin/m17/m17-operational-runbooks.md §2). The proposal's target database is the standing
# one of the service (commerce / weespas / twin); its provenance names this script, the tree and the generator.
set -euo pipefail
service="${1:?usage: ci/h17-reference-baseline.sh commerce|weespas|twin OUT.json [--generated-by WHO]}"
out="${2:?output file}"
generated_by="h17-reference-baseline.sh (engineering tool run)"
if [ "${3:-}" = "--generated-by" ]; then generated_by="${4:?who}"; fi
case "$service" in commerce|weespas|twin) ;; *) echo "unknown service $service" >&2; exit 2 ;; esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/lib.sh
source "$HERE/lib.sh"
venv=commerce; [ "$service" = weespas ] && venv=weespas; [ "$service" = twin ] && venv=twin
py="$(pe_venv "$venv")/bin/python"
[ -x "$py" ] || pe_die "no $venv virtualenv at $py — create it once with: ci/test-backend.sh $venv --collect-only"
tree="$(cd "$HERE/.." && { git rev-parse --short HEAD; git status --porcelain | sha256sum | cut -c1-12; } | paste -sd+)"

pe_start_pg ref
port_var="PE_PG_PORT_ref"; port="${!port_var}"
db="h17ref_${service}"
if [ "$service" = weespas ]; then pe_pg_createdb ref "$db" >/dev/null; else pe_pg_createdb ref "$db" postgis >/dev/null; fi
admin="postgresql+psycopg2://pe@127.0.0.1:$port/$db"
url_as() { echo "postgresql+psycopg2://$1@127.0.0.1:$port/$db"; }
root="$(cd "$HERE/../.." && pwd)"            # the directory that CONTAINS the checkout (import root of PE.*)

( cd "$root" && PE_DB_ADMIN_URL="$admin" "$py" -m PE.ops.db provision --service "$service" --database "$db" ) \
  || pe_die "provisioning the reference instance failed"
case "$service" in
  commerce)
    ( cd "$root" && env COMMERCE_ENV=development DATABASE_URL="$(url_as commerce_app)" \
        COMMERCE_MIGRATION_DATABASE_URL="$(url_as commerce_migrator)" COMMERCE_MIGRATION_SET_ROLE=commerce_owner \
        "$py" -m PE.commerce.scripts.db_migrate apply ) || pe_die "commerce schema install failed" ;;
  weespas)
    ( cd "$root" && env ALEMBIC_DATABASE_URL="$(url_as weespas_migrator)" ALEMBIC_SET_ROLE=weespas_owner \
        DATABASE_URL="$(url_as weespas_app)" SECRET_KEY="h17-reference-$(date +%s%N)" APP_ENV=test \
        "$py" -m PE.weespas.scripts.db_migrate install ) || pe_die "weespas schema install failed" ;;
  twin)
    ( cd "$root" && env TWIN_MIGRATION_DATABASE_URL="$(url_as twin_migrator)" \
        "$py" -m PE.twin.migrate apply --database "$db" ) || pe_die "twin schema install failed" ;;
esac
# the inspector, exactly as the runbook provisions it on the standing database
( cd "$root" && "$py" -m PE.ops.db.drift inspector-sql --service "$service" --database "$db" ) \
  | "$PE_PG_BIN/psql" -h 127.0.0.1 -p "$port" -U pe -d "$db" -v ON_ERROR_STOP=1 -q
# the proposal (taken as the provisioning superuser — read-only transaction), then a scan as the INSPECTOR proves the
# inspector is fit and the reference instance is clean against it (test mode: the proposal is unreviewed)
( cd "$root" && "$py" -m PE.ops.db.drift generate --service "$service" --url "$admin" --out "$out" \
    --generated-by "$generated_by" --target-database "$service" --tree "$tree" \
    --source "disposable reference instance $db built by ci/h17-reference-baseline.sh (role model + migrations)" )
( cd "$root" && "$py" -m PE.ops.db.drift scan --service "$service" --url "$(url_as "${service}_drift_inspector")" \
    --baseline "$out" --json ) || true      # pending_review (exit 2) is the expected answer for an unreviewed proposal
pe_log "baseline proposal written: $out (review status pending_review — a custodian and an independent reviewer decide)"
