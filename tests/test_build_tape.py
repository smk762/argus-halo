"""scripts/build-tape.sh: the bucket mirror, with `mc` faked.

Runs the shell the script hands to the mc container, not a copy of it.
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/build-tape.sh"

MC = """#!/bin/sh
echo "mc $*" >> "$FAKE_LOG"
if [ "$1 $2" = "ls src/tape" ] && [ -n "$FAKE_LS_ERROR" ]; then
  echo "mc: <ERROR> Unable to list folder. $FAKE_LS_ERROR" >&2
  exit 1
fi
"""


def mirror(tmp_path, ls_error=""):
    body = SCRIPT.read_text()
    body = body[body.index('say "mirror blobs'):]
    body = body[body.index("-ec '") + len("-ec '"):]
    body = body[:body.index("\n  '\n")]
    (tmp_path / "mc").write_text(MC)
    (tmp_path / "mc").chmod(0o755)
    log = tmp_path / "calls.log"
    log.touch()
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_LOG": str(log), "FAKE_LS_ERROR": ls_error,
           "SRC_S3_ENDPOINT": "http://s3", "SRC_S3_ACCESS_KEY": "k", "SRC_S3_SECRET_KEY": "s", "SRC_S3_BUCKET": "tape"}
    result = subprocess.run(["sh", "-ec", body], env=env, capture_output=True, text=True, timeout=30)
    return result, "mc mirror" in log.read_text()


def test_a_listed_bucket_is_mirrored(tmp_path):
    result, mirrored = mirror(tmp_path)
    assert result.returncode == 0 and mirrored, result.stderr


def test_a_missing_bucket_is_a_tape_without_blobs(tmp_path):
    result, mirrored = mirror(tmp_path, "Bucket `tape` does not exist.")
    assert result.returncode == 0 and not mirrored
    assert "not found on source" in result.stderr


@pytest.mark.parametrize("error", ["Access Denied.", "read tcp: connection reset by peer"])
def test_any_other_listing_failure_stops_the_build(tmp_path, error):
    result, mirrored = mirror(tmp_path, error)
    assert result.returncode != 0 and not mirrored
    assert error in result.stderr and "not found" not in result.stderr
