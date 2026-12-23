#!/usr/bin/env bash
# ci/netns.sh <cmd…> — run a command in a private network namespace (same uid, no privileges needed).
#
# Why: on a shared development host the network address can be removed and re-added every few seconds (WSL2). Chromium
# aborts in-flight requests on an address change (net::ERR_NETWORK_CHANGED), so a browser journey fails for reasons that
# have nothing to do with the application. Every disposable stack of this repository listens on 127.0.0.1 only, so the
# whole run fits in a namespace that has loopback, plus ONE dummy interface with a private address: WebRTC never offers
# a loopback host candidate, and two pages of one journey must still connect a call. Nothing can leave the namespace
# (no uplink, no route out) — which is also what the suites require (no external call, CLAUDE.md §3).
#
# Put the shared lock OUTSIDE:   flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" ci/netns.sh ci/test-twin-e2e.sh x.e2e.cjs
# `dev/audit/pe-audit run` takes the lock itself:   ci/netns.sh dev/audit/pe-audit run M13 --only-stale
# Without `unshare` (or where user namespaces are disabled) the command runs unchanged.
set -u
if [ "${PE_NO_NETNS:-0}" = "1" ] || ! command -v unshare >/dev/null 2>&1 \
   || ! unshare --user --map-user="$(id -u)" --map-group="$(id -g)" --keep-caps --net true 2>/dev/null; then
  exec "$@"
fi
exec unshare --user --map-user="$(id -u)" --map-group="$(id -g)" --keep-caps --net sh -c \
  'ip link set lo up && ip link add pe0 type dummy && ip addr add 10.213.0.1/24 dev pe0 && ip link set pe0 up && exec "$@"' sh "$@"
