"""TEST HARNESS ONLY — the seeder's SALES phase, in its real execution context, with two probes (H13-SEED, AC-13H-7/8).

Run exactly like the seeder (``python -m PE.dev.seed --apply --phase sales …``, the same argv, environment and
interpreter), in THIS process, with one addition: at the moment the sales phase opens its development-data connection
(devdata.DevData, application_name ``pe-dev-seed:sales``) the probe first tries

  * a TCP connection to 192.0.2.10:80 (TEST-NET-1, RFC 5737 — documentation space, never a real host), and
  * a name lookup of ``pe-seed-probe.invalid`` (RFC 6761 — a name that never exists),

and records what happened to each. With the network guard installed, both are refused by the guard (its message says
so) and counted in the phase's tripwire; the phase then continues on its loopback database connection (libpq, which
the Python audit hook does not see and which went only to a target parse_target accepted).

After the run it prints one line ``SALES-PROBE {json}``: the two attempts, and every module of the payment, receipt,
settlement, notification, messaging and tax families that the sales process had imported (expected: none — the phase
has no application import and no provider adapter, so none can be called).
"""
from __future__ import annotations

import json
import socket
import sys

PROVIDER_PATTERNS = ("payment", "receipt", "settlement", "notification", "notify", "etims", "mpesa", "stk", "sms",
                     "whatsapp", "fcm", "email", "mail", "outbox", "push", "tax", "turn", "scanner")


def main() -> int:
    from PE.dev.seed import __main__ as seed_cli
    from PE.dev.seed import devdata

    attempts: list[dict] = []
    original = devdata.DevData.__init__

    def probing_init(self, *args, **kwargs):
        if kwargs.get("application_name") == "pe-dev-seed:sales":
            def connect():                       # a raw connect (no name lookup first): the connect itself is tried
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.5)
                try:
                    s.connect(("192.0.2.10", 80))
                finally:
                    s.close()

            for what, fn in (("connect 192.0.2.10:80", connect),
                             ("resolve pe-seed-probe.invalid", lambda: socket.getaddrinfo("pe-seed-probe.invalid", 443))):
                try:
                    fn()
                    attempts.append({"what": what, "outcome": "allowed"})
                except OSError as exc:
                    attempts.append({"what": what, "outcome": "refused", "by_guard": "network guard" in str(exc),
                                     "error": str(exc)[:160]})
        return original(self, *args, **kwargs)

    devdata.DevData.__init__ = probing_init
    rc = seed_cli.main(sys.argv[1:])
    loaded = sorted(m for m in sys.modules
                    if m.startswith(("PE.commerce", "PE.weespas")) and any(p in m.lower() for p in PROVIDER_PATTERNS))
    print("SALES-PROBE " + json.dumps({"attempts": attempts, "provider_modules_loaded": loaded}), flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
