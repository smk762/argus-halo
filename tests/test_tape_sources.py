"""scripts/build-tape.sh: how it reads its sources. Each test runs the shipped lines with the tools faked."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "scripts/build-tape.sh").read_text()
HELPERS = """set -euo pipefail
say()  { echo "$*"; }
warn() { echo "warning: $*" >&2; }
die()  { echo "error: $*" >&2; exit 1; }
"""


def part(start, end):
    return SCRIPT[SCRIPT.index(start):SCRIPT.index(end, SCRIPT.index(start))]


def run(tmp_path, body, **fakes):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in fakes.items():
        (bin_dir / name).write_text("#!/usr/bin/env bash\n" + text)
        (bin_dir / name).chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "LOG": str(tmp_path / "log"),
           "CORE_COMPOSE": str(ROOT / "stack/core/compose.yaml"), "SRC_QDRANT_URL": "http://q", "work": str(tmp_path)}
    return subprocess.run(["bash", "-c", HELPERS + body], env=env, capture_output=True, text=True, timeout=30)


def core_major():
    compose = (ROOT / "stack/core/compose.yaml").read_text()
    return int(compose.split("image: postgres:", 1)[1].split(".", 1)[0])


@pytest.mark.parametrize("ahead, ok", [(-1, True), (0, True), (1, False)])
def test_a_pg_dump_newer_than_cores_postgres_stops_the_build(tmp_path, ahead, ok):
    result = run(tmp_path, part("# --- 0b.", "work=\"$(mktemp"),
                 pg_dump=f"echo 'pg_dump (PostgreSQL) {core_major() + ahead}.4 (Debian 1)'")
    assert (result.returncode == 0) is ok, result.stderr
    assert ok or "Postgres" in result.stderr


def dump(tmp_path, url):
    record = 'printf "%s\\n" "$(basename "$0") args=$* PGPASSWORD=${PGPASSWORD-unset}" >> "$LOG"\n'
    body = f"SRC_PG_URL='{url}'\n" + part("# --- 1. lineage", "# --- 2. vectors") + part("samples_total=0;", "# --- 4. manifest")
    (tmp_path / "demo/samples").mkdir(parents=True)
    result = run(tmp_path, body, pg_dump=record + ': > "$work/lineage.sql"\n', psql=record)
    log = tmp_path / "log"
    return result, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("url, bare, password", [
    ("postgresql://argus:s3cret@db:5432/argus", "postgresql://argus@db:5432/argus", "s3cret"),
    ("postgres://argus:p%40s%25s%5Cn@db/argus?sslmode=require", "postgres://argus@db/argus?sslmode=require", "p@s%s\\n"),
    ("postgresql://argus@db/argus", "postgresql://argus@db/argus", "unset"),
    ("postgresql://db:5432/argus", "postgresql://db:5432/argus", "unset"),
])
def test_the_source_password_is_never_an_argument(tmp_path, monkeypatch, url, bare, password):
    monkeypatch.delenv("PGPASSWORD", raising=False)
    result, calls = dump(tmp_path, url)
    assert result.returncode == 0, result.stderr
    assert [c.split()[0] for c in calls] == ["pg_dump", "psql"]
    for call in calls:
        args, given = call.split(" PGPASSWORD=")
        assert args.split()[1] == f"args={bare}" and given == password
    assert password not in result.stdout


@pytest.mark.parametrize("url", ["postgresql://db/argus?user=a&password=s3cret", "host=db password=s3cret", "password = s3cret"])
def test_a_password_parameter_is_refused_without_repeating_it(tmp_path, url):
    result, calls = dump(tmp_path, url)
    assert result.returncode != 0 and calls == []
    assert "PGPASSWORD" in result.stderr and "s3cret" not in result.stdout + result.stderr


@pytest.mark.parametrize("password", ["s3@cret", "s3/cret", "s3/a@cret", "s3?a/cret"])
def test_an_unescaped_password_is_refused_without_repeating_it(tmp_path, password):
    result, calls = dump(tmp_path, f"postgresql://argus:{password}@db/argus")
    assert result.returncode != 0 and calls == []
    assert "Percent-encode" in result.stderr and "cret" not in result.stdout + result.stderr


JQ = """exec python3 -c 'import json, sys
r = json.load(sys.stdin)["result"]
print(*([c["name"] for c in r["collections"]] if "collections" in sys.argv[1] else [r["name"]]), sep="\\n")' "$2"
"""  # the two queries the loop makes; jq itself may not be installed


def snapshots(tmp_path, name, download="exit 0"):
    (tmp_path / "qdrant").mkdir()
    curl = f"""echo "$*" >> "$LOG"
case "$*" in
  *"-X POST"*) echo '{{"result":{{"name":"s1"}}}}' ;;
  *"-X DELETE"*) ;;
  *" -o "*) {download} ;;
  *) echo '{{"result":{{"collections":[{{"name":"{name}"}}]}}}}' ;;
esac
"""
    result = run(tmp_path, part('collections="$(curl', "# --- 3. blobs"), curl=curl, jq=JQ)
    return result, (tmp_path / "log").read_text()


@pytest.mark.parametrize("download, ok", [("exit 0", True), ("exit 18", False)])
def test_the_source_snapshot_is_deleted_even_when_its_download_fails(tmp_path, download, ok):
    result, log = snapshots(tmp_path, "captions", download)
    assert (result.returncode == 0) is ok, result.stderr
    assert "-X DELETE http://q/collections/captions/snapshots/s1" in log


@pytest.mark.parametrize("name", ["a b", "a#b", "a?b", "a%2Fb", "a/b"])
def test_a_collection_name_the_restore_cannot_address_is_refused(tmp_path, name):
    result, log = snapshots(tmp_path, name)
    assert result.returncode != 0 and name in result.stderr
    assert "POST" not in log


def test_a_seed_link_out_of_its_directory_is_left_out_of_the_tape(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("private")
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.png").write_text("image")
    (src / "sub/inside").symlink_to("../a.png")
    (src / "absolute").symlink_to(secret)
    (src / "sub/climbs").symlink_to("../../secret")
    body = part("demo_files=0", "capture_tree samples ") + f'capture_tree samples "{src}" samples\n'
    result = run(tmp_path, body)
    assert result.returncode == 0, result.stderr
    dest = tmp_path / "demo/samples"
    assert sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if not p.is_dir()) == ["a.png", "sub/inside"]
    assert "absolute" in result.stderr and "sub/climbs" in result.stderr
    assert (src / "absolute").is_symlink() and secret.read_text() == "private"


def test_an_absolute_link_into_the_seed_directory_leads_to_the_copy(tmp_path):
    src = tmp_path / "src"
    (src / "sub/deep").mkdir(parents=True)
    (src / "a.png").write_text("image")
    (src / "sub/deep/abs").symlink_to(src / "a.png")
    (src / "dir").symlink_to(src / "sub")
    (src / "chain").symlink_to(src / "sub/deep/abs")
    (tmp_path / "src-other").write_text("private")
    (src / "sibling").symlink_to(tmp_path / "src-other")
    (tmp_path / "alias").symlink_to(src)  # the operator may name the directory through a link of its own
    (src / "via-alias").symlink_to(tmp_path / "alias/a.png")
    body = part("demo_files=0", "capture_tree samples ") + f'capture_tree samples "{tmp_path / "alias"}" samples\n'
    result = run(tmp_path, body)
    assert result.returncode == 0, result.stderr
    dest = tmp_path / "demo/samples"
    links = {str(p.relative_to(dest)): os.readlink(p) for p in dest.rglob("*") if p.is_symlink()}
    assert links.pop("chain") in ("sub/deep/abs", "a.png")
    assert links == {"sub/deep/abs": "../../a.png", "dir": "sub", "via-alias": "a.png"}
    assert (dest / "chain").read_text() == "image"
    assert "sibling" in result.stderr
    assert (src / "sub/deep/abs").readlink() == src / "a.png"
