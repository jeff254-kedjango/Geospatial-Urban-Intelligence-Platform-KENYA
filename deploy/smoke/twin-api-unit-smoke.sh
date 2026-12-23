#!/usr/bin/env bash
# deploy/smoke/twin-api-unit-smoke.sh — the deployment smoke test of the twin API unit on a REAL host (hardening of
# 2026-12-23, task 3). Run it as root on the deployment host AFTER installing deploy/twin-api.service.example as
# /etc/systemd/system/twin-api.service (adapted) and /etc/pe/twin-api.env (TWIN_ENV=production, TWIN_BIM_ROOT, …).
#
#   sudo deploy/smoke/twin-api-unit-smoke.sh [unit-name] [python] [port]
#
# It proves, on the host, what the repository cannot:
#   S1  the unit file is valid (systemd-analyze verify) and its exposure is reported (systemd-analyze security)
#   S2  the service STARTS with the required protections active: ExecStartPre (worker sandbox under this unit)
#       and ExecStartPost (the API's own readiness: sandbox complete, filter verified) both passed; the main process
#       has NoNewPrivs 1, seccomp mode 2, no capability (effective / bounding / ambient)
#   S3  legitimate BIM work under the unit's restrictions: a worker started exactly as the API starts them reports
#       the full sandbox and a verified filter, three times in a row
#   S4  worker recovery: a worker killed mid-start (SIGKILL to its process group) leaves nothing behind, and the next
#       worker and /readyz/bim are fine
#   S5  INSUFFICIENT configurations are REFUSED: transient copies of the unit with RestrictNamespaces=yes, and with
#       the @mount system calls removed, fail to start (the preflight refuses) — the service is not left running
#       without its sandbox
# Exit 0 only when every check passed. Nothing is changed except the transient units it starts and stops.
# Status of this script in the repository: NOT RUN (no deployment host exists yet; the development host has no
# systemd and no root). Its result is recorded with `pe-audit record` when it has been run on a host.
set -u
UNIT="${1:-twin-api.service}"
PY="${2:-/opt/pe/venvs/twin/bin/python}"
PORT="${3:-8005}"
pass=0; fail=0
ok()  { echo "PASS  $*"; pass=$((pass + 1)); }
bad() { echo "FAIL  $*"; fail=$((fail + 1)); }
[ "$(id -u)" = 0 ] || { echo "run as root on the deployment host" >&2; exit 2; }
command -v systemctl >/dev/null || { echo "systemd is required" >&2; exit 2; }
UNIT_FILE="$(systemctl show -P FragmentPath "$UNIT")"
[ -f "$UNIT_FILE" ] || { echo "unit $UNIT is not installed" >&2; exit 2; }
ACCOUNT="$(systemctl show -P User "$UNIT")"; WD="$(systemctl show -P WorkingDirectory "$UNIT")"
ENVFILE="$(systemctl show -P EnvironmentFiles "$UNIT" | awk '{print $1}')"
echo "unit $UNIT ($UNIT_FILE) account=$ACCOUNT wd=$WD env=$ENVFILE arch=$(uname -m) kernel=$(uname -r) systemd=$(systemctl --version | head -1)"

# S1 ------------------------------------------------------------------------------------------------------------------
if systemd-analyze verify "$UNIT_FILE" 2>&1 | tee /dev/stderr | grep -qiE 'error|invalid|unknown'; then
  bad "S1 systemd-analyze verify reports a problem"
else ok "S1 systemd-analyze verify"; fi
systemd-analyze security "$UNIT" --no-pager 2>/dev/null | tail -n 1 | sed 's/^/      exposure: /'

# S2 ------------------------------------------------------------------------------------------------------------------
systemctl restart "$UNIT"
sleep 1
if systemctl is-active --quiet "$UNIT"; then ok "S2 the service started (preflight and readiness gate passed)"
else bad "S2 the service did not start: $(systemctl status "$UNIT" --no-pager -n 20 | tail -n 20)"; fi
MAIN="$(systemctl show -P MainPID "$UNIT")"
if [ -n "$MAIN" ] && [ "$MAIN" != 0 ]; then
  st="/proc/$MAIN/status"
  [ "$(awk '/^NoNewPrivs:/{print $2}' "$st")" = 1 ] && ok "S2 NoNewPrivs 1" || bad "S2 NoNewPrivs is not 1"
  [ "$(awk '/^Seccomp:/{print $2}' "$st")" = 2 ] && ok "S2 seccomp filter mode" || bad "S2 seccomp is not in filter mode"
  for c in CapEff CapBnd CapAmb; do
    [ "$(awk "/^$c:/{print \$2}" "$st")" = 0000000000000000 ] && ok "S2 $c empty" || bad "S2 $c is not empty"
  done
fi
body="$(curl -fsS "http://127.0.0.1:$PORT/readyz/bim" 2>/dev/null || true)"
if echo "$body" | "$PY" -c 'import json,sys; b=json.load(sys.stdin); s=b["checks"]["sandbox"]; sys.exit(0 if b["status"]=="ready" and s["complete"] and s["seccomp_verified"] and s["mode"]=="required" else 1)' 2>/dev/null; then
  ok "S2 /readyz/bim: ready, sandbox complete, filter verified"
else bad "S2 /readyz/bim does not report a complete verified sandbox: $body"; fi

# the worker exactly as the API starts it, under THIS unit's properties (transient unit with the same settings)
probe() {
  systemd-run --quiet --wait --pipe --collect -p User="$ACCOUNT" -p WorkingDirectory="$WD" \
    -p EnvironmentFile="$ENVFILE" "$@" \
    $(systemctl show "$UNIT" -p NoNewPrivileges -p CapabilityBoundingSet -p RestrictNamespaces -p ProtectSystem \
        -p ProtectHome -p PrivateTmp -p PrivateDevices -p ProtectKernelTunables -p ProtectKernelModules \
        -p ProtectControlGroups -p ProtectProc -p ProcSubset -p RestrictAddressFamilies -p SystemCallArchitectures \
        -p SystemCallErrorNumber -p ReadWritePaths -p ReadOnlyPaths --no-pager | sed 's/^/-p /' | tr '\n' ' ') \
    -p "SystemCallFilter=@system-service @mount" \
    -p "SystemCallFilter=~@clock @cpu-emulation @debug @module @obsolete @raw-io @reboot @swap" \
    "$PY" -m PE.twin.bim sandbox-probe --mode required
}

# S3 ------------------------------------------------------------------------------------------------------------------
for i in 1 2 3; do
  if probe >/tmp/twin-smoke-probe.$$ 2>&1 && "$PY" -c 'import json,sys; r=json.load(open(sys.argv[1])); s=r["sandbox"]; sys.exit(0 if s["complete"] and s["seccomp_verified"] else 1)' /tmp/twin-smoke-probe.$$; then
    ok "S3 worker $i: full sandbox, filter verified"
  else bad "S3 worker $i: $(tail -c 600 /tmp/twin-smoke-probe.$$)"; fi
done

# S4 ------------------------------------------------------------------------------------------------------------------
( probe >/dev/null 2>&1 & echo $! > /tmp/twin-smoke-bg.$$; wait ) &
sleep 2
pkill -KILL -u "$ACCOUNT" -f 'PE.twin.bim|pe-bim' 2>/dev/null || true
sleep 2
left="$(pgrep -u "$ACCOUNT" -f 'pe-bim-selftest|pe-bim-job' | grep -v "^$MAIN\$" || true)"
[ -z "$left" ] && ok "S4 a killed worker left no process" || bad "S4 processes left: $left"
probe >/dev/null 2>&1 && ok "S4 the next worker is complete" || bad "S4 the next worker failed"
systemctl is-active --quiet "$UNIT" && ok "S4 the service is still active" || bad "S4 the service is not active"
"$PY" -m PE.twin.bim ready-check --url "http://127.0.0.1:$PORT/readyz/bim" --timeout 30 >/dev/null \
  && ok "S4 readiness still complete and verified" || bad "S4 readiness degraded"
rm -f /tmp/twin-smoke-probe.$$ /tmp/twin-smoke-bg.$$

# S5 ------------------------------------------------------------------------------------------------------------------
for weaken in "RestrictNamespaces=yes" "SystemCallFilter=~@mount"; do
  if probe -p "$weaken" >/dev/null 2>&1; then
    bad "S5 with $weaken the worker preflight still PASSED (it must refuse)"
  else ok "S5 with $weaken the preflight refuses (the unit would not start)"; fi
done

echo "RESULT: $pass passed, $fail failed"
[ "$fail" = 0 ]
