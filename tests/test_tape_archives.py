"""scripts/build-tape.sh packs two archives: core's stores, and the demo host's seed. Neither holds the other's."""
import os
import shutil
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


MC = """#!{bash}
echo "$*" >> "$MC_LOG"
[ "$1 $2" != "share download" ] || printf 'URL: x\\nExpire: 7 days\\nShare: https://r2/%s?sig=1\\n' "$4"
"""


def test_both_archives_are_published_with_only_what_the_mc_image_has(tmp_path):
    # That image has a shell and mc, but no sed, grep or awk.
    bash = shutil.which("bash")
    (tmp_path / "mc").write_text(MC.replace("{bash}", bash))
    (tmp_path / "mc").chmod(0o755)
    body = SCRIPT.read_text().split("--entrypoint sh \"$MC_IMAGE\" -ec '")[-1].rsplit("'", 1)[0]
    env = {"PATH": str(tmp_path), "MC_LOG": str(tmp_path / "log"), "R2_ENDPOINT": "e", "R2_ACCESS_KEY_ID": "i",
           "R2_SECRET_ACCESS_KEY": "s", "R2_BUCKET": "b", "R2_URL_EXPIRY": "168h"}
    done = subprocess.run([bash, "-ec", body], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    lines = [ln for ln in done.stdout.splitlines() if ln]
    assert [ln.split()[4] for ln in lines[::2]] == ["tape_dump_url", "demo_tape_dump_url"]
    assert lines[1::2] == ["https://r2/r2/b/tape.tar.zst?sig=1", "https://r2/r2/b/demo-tape.tar.zst?sig=1"]
