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
