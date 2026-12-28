"""scripts/build-tape.sh packs two archives: core's stores, and the demo host's seed. Neither holds the other's."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/build-tape.sh"


def packed(tmp_path):
    work, bindir = tmp_path / "work", tmp_path / "bin"
    for name in ("MANIFEST", "lineage.sql", "qdrant/c.snapshot", "blobs/x", "demo/quarry/pool.db"):
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(name)
    bindir.mkdir()
    (bindir / "zstd").write_text("#!/usr/bin/env bash\nexec cat\n")  # tar --zstd runs it
    (bindir / "zstd").chmod(0o755)
    body = SCRIPT.read_text()
    out = next(ln for ln in body.splitlines() if ln.startswith("DEMO_OUT="))
    body = body[body.index("pack() {"):]
    body = body[:body.index('say "built')]
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "work": str(work), "OUT": str(tmp_path / "tape.tar.zst")}
    subprocess.run(["bash", "-euc", f"{out}\n{body}"], env=env, check=True, capture_output=True, text=True, timeout=30)
    return [{line.split("/")[0] for line in subprocess.run(
        ["tar", "-tf", str(tmp_path / name)], check=True, capture_output=True, text=True, timeout=30).stdout.splitlines()}
        for name in ("tape.tar.zst", "demo-tape.tar.zst")]


def test_each_archive_holds_only_its_own_hosts_data(tmp_path):
    core, demo = packed(tmp_path)
    assert core == {"MANIFEST", "lineage.sql", "qdrant", "blobs"}
    assert demo == {"MANIFEST", "demo"}
