"""M17-D4 / D5 — ISOLATED, NON-PRODUCTION post-quantum prototypes and measurements (24 §5; never imported by a
service; production configuration refuses any PQ algorithm until OD-45 approval + independent review — D7 / D10).

    python -m PE.dev.pq.prototype [--json OUT] [--rounds N]

  D5  ML-DSA-44 / 65 / 87 (FIPS 204, `cryptography` 50.0.2 on OpenSSL 3.5.10) as a JWS-style token signature
      (header.payload.signature, alg "ML-DSA-65" …) beside RS256-2048 / 3072: key, signature and token sizes; sign
      and verify latency; fit against the limits that bind a token here (an Authorization header: nginx
      large_client_header_buffers 8 KiB; pe_auth.statement / establish: 8192 characters). SLH-DSA (FIPS 205):
      not exposed by any installed library — recorded, not worked around.
  D4  ML-KEM-768 (FIPS 203) encapsulation; a hybrid X25519 + ML-KEM-768 key establishment (both shared secrets
      through HKDF-SHA256 — the X-Wing / TLS-hybrid shape); and a REAL TLS 1.3 hop between two Python processes on
      the services' OpenSSL 3.5.10, through a relay that parses the ClientHello / ServerHello key_share to show which
      group was negotiated (0x11EC = X25519MLKEM768) and the handshake time, against a classical-only peer.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import ssl
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, mldsa, mlkem, padding, rsa, x25519
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.x509.oid import NameOID

HEADER_LIMIT = 8192          # nginx large_client_header_buffers 8k (one header line)
STATEMENT_LIMIT = 8192       # pe_auth.establish / statement refuse longer input


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _time(fn, rounds: int) -> float:
    xs = []
    for _ in range(rounds):
        t = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t) * 1000)
    return round(statistics.median(xs), 3)


def signatures(rounds: int) -> list[dict]:
    claims = {"iss": "weespas-api", "aud": "pe-db:commerce", "pur": "phone_visibility", "sub": "u" * 36,
              "iat": 1766500000, "exp": 1766500120, "jti": "j" * 24, "pvk": "granted", "shp": "s" * 36,
              "ref": "r" * 36, "nv": "2026-12-23"}
    payload = b64(json.dumps(claims, separators=(",", ":")).encode())
    out = []
    algs = [("RS256-2048", lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)),
            ("RS256-3072", lambda: rsa.generate_private_key(public_exponent=65537, key_size=3072)),
            ("ML-DSA-44", mldsa.MLDSA44PrivateKey.generate), ("ML-DSA-65", mldsa.MLDSA65PrivateKey.generate),
            ("ML-DSA-87", mldsa.MLDSA87PrivateKey.generate)]
    for name, gen in algs:
        key = gen()
        header = b64(json.dumps({"alg": name.split("-2")[0].split("-3")[0] if name.startswith("RS") else name,
                                 "typ": "pe-dbs+jwt", "kid": "proto"}).encode())
        msg = f"{header}.{payload}".encode()
        if name.startswith("RS"):
            sign = lambda: key.sign(msg, padding.PKCS1v15(), hashes.SHA256())                  # noqa: E731
            sig = sign()
            verify = lambda: key.public_key().verify(sig, msg, padding.PKCS1v15(), hashes.SHA256())  # noqa: E731
        else:
            sign = lambda: key.sign(msg)                                                       # noqa: E731
            sig = sign()
            verify = lambda: key.public_key().verify(sig, msg)                                 # noqa: E731
        pub = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        token = f"{header}.{payload}.{b64(sig)}"
        out.append({"alg": name, "public_key_bytes": len(pub), "signature_bytes": len(sig), "token_chars": len(token),
                    "fits_header_8k": len("Authorization: Bearer ") + len(token) <= HEADER_LIMIT,
                    "fits_pe_auth_8192": len(token) <= STATEMENT_LIMIT,
                    "sign_ms_median": _time(sign, rounds), "verify_ms_median": _time(verify, rounds)})
    out.append({"alg": "SLH-DSA (FIPS 205)", "status": "UNSUPPORTED in the installed stack: cryptography 50.0.2 exposes "
                "no slhdsa module; no other installed library provides it — recorded, not worked around"})
    return out


def kem(rounds: int) -> list[dict]:
    out = []
    dk = mlkem.MLKEM768PrivateKey.generate()
    ek = dk.public_key()
    ek_bytes = ek.public_bytes_raw() if hasattr(ek, "public_bytes_raw") else ek.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ss, ct = ek.encapsulate()
    assert dk.decapsulate(ct) == ss
    out.append({"kem": "ML-KEM-768", "encapsulation_key_bytes": len(ek_bytes), "ciphertext_bytes": len(ct),
                "shared_secret_bytes": len(ss), "keygen_ms_median": _time(mlkem.MLKEM768PrivateKey.generate, rounds),
                "encaps_ms_median": _time(ek.encapsulate, rounds), "decaps_ms_median": _time(lambda: dk.decapsulate(ct), rounds)})

    def hybrid():
        a, b = x25519.X25519PrivateKey.generate(), x25519.X25519PrivateKey.generate()
        k1 = a.exchange(b.public_key())
        k2, c = ek.encapsulate()
        assert dk.decapsulate(c) == k2
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"pe-hybrid-x25519-mlkem768/1").derive(k1 + k2)
    assert len(hybrid()) == 32
    out.append({"kem": "X25519 + ML-KEM-768 (HKDF-SHA256 combiner)", "client_share_bytes": 32 + len(ek_bytes),
                "server_share_bytes": 32 + len(ct), "establish_ms_median": _time(hybrid, rounds)})
    return out


# ---- the TLS hop ------------------------------------------------------------------------------------------------------
GROUPS = {0x11EC: "X25519MLKEM768", 0x001D: "x25519", 0x0017: "secp256r1", 0x0018: "secp384r1", 0x0201: "MLKEM512",
          0x0202: "MLKEM768", 0x0203: "MLKEM1024", 0x11EB: "SecP256r1MLKEM768"}


def _key_share_groups(record: bytes, server: bool) -> list[str]:
    """Group ids of the key_share extension (51) in a ClientHello (all offered) or ServerHello (the chosen one)."""
    try:
        if record[0] != 22:
            return []
        hs = record[5:]
        p = 4 + 2 + 32
        sid = hs[p]; p += 1 + sid
        if server:
            p += 2 + 1
        else:
            cs = struct.unpack(">H", hs[p:p + 2])[0]; p += 2 + cs
            cm = hs[p]; p += 1 + cm
        ext_len = struct.unpack(">H", hs[p:p + 2])[0]; p += 2
        end = p + ext_len
        while p < end:
            et, el = struct.unpack(">HH", hs[p:p + 4]); p += 4
            body = hs[p:p + el]; p += el
            if et != 51:
                continue
            if server:
                return [GROUPS.get(struct.unpack(">H", body[:2])[0], hex(struct.unpack(">H", body[:2])[0]))]
            groups, q = [], 2
            while q < len(body):
                g, kl = struct.unpack(">HH", body[q:q + 4]); q += 4 + kl
                groups.append(GROUPS.get(g, hex(g)))
            return groups
    except (IndexError, struct.error):
        return []
    return []


def _cert(tmp: str) -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + __import__("datetime").timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    c, k = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
    open(c, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(k, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return c, k


def tls_hop(rounds: int, classical_server: bool) -> dict:
    """A TLS 1.3 hop: a server PROCESS (the services' Python / OpenSSL) and this process as client, through a relay
    that records the first record of each direction. `classical_server`: the server restricted to x25519."""
    tmp = tempfile.mkdtemp(prefix="pe-pq-")
    cert, key = _cert(tmp)
    server_code = (
        "import socket, ssl, sys\n"
        "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.minimum_version = ssl.TLSVersion.TLSv1_3\n"
        f"ctx.load_cert_chain({cert!r}, {key!r})\n"
        + ("ctx.set_ecdh_curve('X25519')\n" if classical_server else "")
        + "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(64); print(s.getsockname()[1], flush=True)\n"
        "while True:\n"
        "    c, _ = s.accept()\n"
        "    try:\n"
        "        t = ctx.wrap_socket(c, server_side=True); t.sendall(b'ok'); t.close()\n"
        "    except Exception:\n"
        "        c.close()\n")
    srv = subprocess.Popen([sys.executable, "-c", server_code], stdout=subprocess.PIPE, text=True)
    try:
        port = int(srv.stdout.readline())
        seen = {"client": [], "server": []}

        def relay_once(lsock):
            c, _ = lsock.accept()
            u = socket.create_connection(("127.0.0.1", port))
            first = {"client": True, "server": True}

            def pipe(a, b, who):
                try:
                    while True:
                        d = a.recv(65536)
                        if not d:
                            break
                        if first[who]:
                            first[who] = False
                            seen[who] = _key_share_groups(d, server=(who == "server"))
                        b.sendall(d)
                except OSError:
                    pass
                finally:
                    try:
                        b.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
            ts = [threading.Thread(target=pipe, args=(c, u, "client")), threading.Thread(target=pipe, args=(u, c, "server"))]
            for t in ts:
                t.start()
            for t in ts:
                t.join(5)
            c.close(); u.close()

        lsock = socket.socket(); lsock.bind(("127.0.0.1", 0)); lsock.listen(1)
        th = threading.Thread(target=relay_once, args=(lsock,)); th.start()
        cctx = ssl.create_default_context(cafile=cert)
        with socket.create_connection(("127.0.0.1", lsock.getsockname()[1])) as raw:
            with cctx.wrap_socket(raw, server_hostname="localhost") as t:
                assert t.recv(2) == b"ok"
                version = t.version()
        th.join(5)

        def one():
            with socket.create_connection(("127.0.0.1", port)) as raw:
                with cctx.wrap_socket(raw, server_hostname="localhost") as t:
                    t.recv(2)
        return {"server": "classical-only (x25519)" if classical_server else "OpenSSL 3.5 defaults",
                "openssl": ssl.OPENSSL_VERSION, "tls_version": version, "client_offered": seen["client"],
                "negotiated": (seen["server"] or ["?"])[0], "handshake_ms_median": _time(one, rounds)}
    finally:
        srv.kill()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.dev.pq.prototype")
    ap.add_argument("--json")
    ap.add_argument("--rounds", type=int, default=30)
    a = ap.parse_args(argv)
    report = {"isolated_prototype": True, "production": "REFUSED by policy until OD-45 + independent review",
              "python": sys.version.split()[0], "openssl": ssl.OPENSSL_VERSION,
              "signatures": signatures(a.rounds), "kem": kem(a.rounds),
              "tls": [tls_hop(a.rounds, classical_server=False), tls_hop(a.rounds, classical_server=True)]}
    text = json.dumps(report, indent=1)
    if a.json:
        open(a.json, "w").write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
