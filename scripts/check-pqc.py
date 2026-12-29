#!/usr/bin/env python3
"""Check that both TLS legs of the demo use post-quantum key agreement.

    CLOUDFLARE_API_TOKEN=... python3 scripts/check-pqc.py --zone dragonhound.dev --host argus.dragonhound.dev

Edge (browser -> Cloudflare), from the zone API (token needs Zone Settings:Read):
  tls_1_3 on, min_tls_version 1.3 (--min-tls 1.2 accepts 1.2, and then the
  cipher list must hold only ECDHE+AEAD suites), ssl strict.
Edge, live (--host; needs OpenSSL 3.5+ here): a handshake restricted to
  X25519MLKEM768 succeeds, and TLS versions below the minimum are refused.
Origin (Cloudflare -> Caddy): the zone's origin_post_quantum_encryption is not
  off, the Caddyfile does not narrow `curves`, and the pinned Caddy image,
  booted locally in Docker, completes an X25519MLKEM768-only handshake. Caddy
  is Go crypto/tls, not OpenSSL, so its PQ support comes with the Go version the
  image was built with. The real origin cannot be probed from outside: it only
  answers Cloudflare's ranges.

Each part is skipped when its input is missing (no token, no --host, no docker).
Exits 1 if any check fails.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.cloudflare.com/client/v4"
PQ_GROUP = "X25519MLKEM768"
# ECDHE with an AEAD: forward secrecy, no CBC, no RSA key exchange.
MODERN_CIPHERS = {
    "ECDHE-ECDSA-AES128-GCM-SHA256", "ECDHE-ECDSA-AES256-GCM-SHA384",
    "ECDHE-ECDSA-CHACHA20-POLY1305", "ECDHE-RSA-AES128-GCM-SHA256",
    "ECDHE-RSA-AES256-GCM-SHA384", "ECDHE-RSA-CHACHA20-POLY1305",
}
OPENSSL_VERSION_FLAG = {"1.0": "-tls1", "1.1": "-tls1_1", "1.2": "-tls1_2", "1.3": "-tls1_3"}
S_CLIENT_TIMEOUT = 20
ORIGIN_START_TIMEOUT = 30  # for the locally booted Caddy to complete a handshake
# What s_client prints when the other end turned the handshake down, as opposed to never answering it.
TLS_REFUSAL = re.compile(r"alert (?:protocol version|handshake failure|insufficient security)|unsupported protocol", re.I)

results = []


def report(status, check, detail=""):
    results.append(status)
    print(f"{status:4}  {check}" + (f": {detail}" if detail else ""))


def cf_get(token, path):
    url = f"{API}{path}"
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise RuntimeError(f"refusing a non-http(s) URL: {url!r}")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:
        # The API answers errors in JSON; an edge or proxy in front of it answers HTML or text.
        try:
            message = json.loads(e.read())["errors"][0]["message"]
        except (ValueError, LookupError, TypeError):
            message = e.reason
        raise RuntimeError(f"HTTP {e.code}: {message}") from None


def check_zone(token, zone, min_tls):
    zone_id = zone
    if not re.fullmatch(r"[0-9a-f]{32}", zone):
        found = cf_get(token, f"/zones?name={zone}")
        if not found:
            report("FAIL", "zone lookup", f"no zone named {zone} visible to this token")
            return
        zone_id = found[0]["id"]

    def setting(name, path=None):
        try:
            return cf_get(token, path or f"/zones/{zone_id}/settings/{name}")["value"]
        except RuntimeError as e:
            report("FAIL", name, f"could not read ({e})")
            return None

    print("-- edge settings (zone API)")
    v = setting("tls_1_3")
    if v is not None:
        report("ok" if v in ("on", "zrt") else "FAIL", "tls_1_3", v)

    v = setting("min_tls_version")
    if v is not None:
        report("ok" if float(v) >= float(min_tls) else "FAIL", "min_tls_version", f"{v} (want >= {min_tls})")
        if float(v) < 1.3:
            ciphers = setting("ciphers")
            if ciphers is not None:
                legacy = sorted(set(ciphers) - MODERN_CIPHERS)
                if not ciphers:
                    report("FAIL", "ciphers", "empty = Cloudflare default, which still allows CBC suites for TLS 1.2")
                elif legacy:
                    report("FAIL", "ciphers", "legacy suites: " + ", ".join(legacy))
                else:
                    report("ok", "ciphers", f"{len(ciphers)} ECDHE+AEAD suites")
        else:
            report("ok", "ciphers", "n/a: TLS 1.3 only, every suite is AEAD")

    v = setting("ssl")
    if v is not None:
        report("ok" if v == "strict" else "FAIL", "ssl", f"{v} (dns.tf sets strict)")

    print("-- origin setting (zone API)")
    v = setting("origin_post_quantum_encryption", f"/zones/{zone_id}/cache/origin_post_quantum_encryption")
    if v == "preferred":
        report("ok", "origin_post_quantum_encryption", v)
    elif v == "supported":
        report("ok", "origin_post_quantum_encryption",
               "supported: PQ when the origin asks for it (Caddy does, costing a HelloRetryRequest); "
               "'preferred' sends the PQ key share up front")
    elif v is not None:
        report("FAIL", "origin_post_quantum_encryption", f"{v}: Cloudflare -> origin stays classical")


def s_client(host, port, *flags, servername=None):
    cmd = ["openssl", "s_client", "-connect", f"{host}:{port}", "-servername", servername or host, *flags]
    try:
        p = subprocess.run(cmd, input=b"", capture_output=True, timeout=S_CLIENT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return 1, f"no answer within {S_CLIENT_TIMEOUT}s"
    return p.returncode, (p.stdout + p.stderr).decode(errors="replace")


def failure(out):
    """The line of s_client's output that says why it failed."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return next((line for line in lines if ":error:" in line), lines[-1] if lines else "no output")


def check_edge_live(host, min_tls):
    print(f"-- edge, live ({host})")
    rc, out = s_client(host, 443, "-tls1_3", "-groups", PQ_GROUP)
    if rc == 0:
        report("ok", f"{PQ_GROUP} handshake", "edge negotiated hybrid PQ key agreement")
    else:
        what = "edge refused it" if TLS_REFUSAL.search(out) else "no TLS answer"
        report("FAIL", f"{PQ_GROUP} handshake", f"{what}: {failure(out)}")
    for version, flag in OPENSSL_VERSION_FLAG.items():
        if float(version) >= float(min_tls):
            continue
        rc, out = s_client(host, 443, flag)
        if "unknown option" in out.lower() or "no protocols available" in out.lower():
            report("skip", f"TLS {version} refused", "local OpenSSL cannot offer it")
        elif rc == 0:
            report("FAIL", f"TLS {version} refused", "edge accepted it")
        elif TLS_REFUSAL.search(out):
            report("ok", f"TLS {version} refused")
        else:
            # A DNS, connect or timeout failure says nothing about what the edge accepts.
            report("FAIL", f"TLS {version} refused", f"not shown, no TLS answer: {failure(out)}")


def caddy_pin():
    m = re.search(r"^\s*image:\s*(caddy:\S+)", (ROOT / "stack/demo/compose.yaml").read_text(), re.M)
    return m.group(1)


def check_origin_static():
    print("-- origin config (stack/demo/Caddyfile)")
    curves = re.findall(r"^\s*curves\s+(.*)$", (ROOT / "stack/demo/Caddyfile").read_text(), re.M)
    if not curves:
        report("ok", "Caddyfile curves", "unset: Caddy's defaults, which lead with x25519mlkem768")
    for line in curves:
        bad = "x25519mlkem768" not in line.lower()
        report("FAIL" if bad else "ok", "Caddyfile curves", line.strip())


def check_origin_image():
    image = caddy_pin()
    print(f"-- origin image ({image}, booted locally)")
    conf = "{\n\tadmin off\n\tskip_install_trust\n}\nhttps://localhost:8443 {\n\ttls internal\n\trespond ok\n}\n"
    with tempfile.TemporaryDirectory() as d:
        path = Path(d, "Caddyfile")
        path.write_text(conf)
        path.chmod(0o644)
        cid = None
        try:
            # docker run may pull the pinned image; the rest are local daemon calls.
            cid = subprocess.run(
                ["docker", "run", "-d", "--rm", "-p", "127.0.0.1::8443",
                 "-v", f"{path}:/etc/caddy/Caddyfile:ro", image],
                capture_output=True, text=True, check=True, timeout=180).stdout.strip()
            port = subprocess.run(["docker", "port", cid, "8443/tcp"], capture_output=True,
                                  text=True, check=True, timeout=20).stdout.split(":")[-1].strip()
            deadline = time.monotonic() + ORIGIN_START_TIMEOUT
            while True:
                rc, out = s_client("127.0.0.1", port, "-tls1_3", "-groups", PQ_GROUP, servername="localhost")
                if rc == 0 or time.monotonic() >= deadline:
                    break
                time.sleep(1)
            go = subprocess.run(["docker", "exec", cid, "caddy", "build-info"],
                                capture_output=True, text=True, timeout=20).stdout
            go = (re.search(r"^go\s+(\S+)", go, re.M) or [None, "go ?"])[1]
            if rc == 0:
                report("ok", f"{PQ_GROUP} handshake", f"pinned Caddy accepts it (built with {go})")
            else:
                what = "refused it" if TLS_REFUSAL.search(out) else "gave no TLS answer"
                report("FAIL", f"{PQ_GROUP} handshake", f"pinned Caddy {what} (built with {go}): {failure(out)}")
        finally:
            if cid:
                subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=20)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zone", default=os.environ.get("CLOUDFLARE_ZONE_ID", "dragonhound.dev"),
                    help="zone name or id (default: $CLOUDFLARE_ZONE_ID, else dragonhound.dev)")
    ap.add_argument("--host", help="proxied hostname to probe live (e.g. the stack's domain)")
    ap.add_argument("--min-tls", choices=["1.2", "1.3"], default="1.3")
    args = ap.parse_args()

    have_openssl = shutil.which("openssl") is not None
    if have_openssl:
        rc, out = s_client("127.0.0.1", 1, "-groups", PQ_GROUP)
        if "group" in out.lower() and ("unknown" in out.lower() or "failed" in out.lower()):
            print(f"note: local OpenSSL does not know {PQ_GROUP} (needs 3.5+); live probes skipped")
            have_openssl = False

    token = os.environ.get("CLOUDFLARE_API_TOKEN")
    if token:
        check_zone(token, args.zone, args.min_tls)
    else:
        report("skip", "zone API", "set CLOUDFLARE_API_TOKEN (Zone Settings:Read)")

    if args.host and have_openssl:
        check_edge_live(args.host, args.min_tls)
    else:
        report("skip", "edge, live", "needs OpenSSL 3.5+" if args.host else "pass --host")

    check_origin_static()
    if shutil.which("docker") and have_openssl:
        check_origin_image()
    else:
        report("skip", "origin image", "needs docker and OpenSSL 3.5+")

    failed = results.count("FAIL")
    print(f"\n{failed} failed, {results.count('ok')} ok, {results.count('skip')} skipped")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
