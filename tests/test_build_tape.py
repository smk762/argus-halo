"""scripts/build-tape.sh: the bucket mirror and R2 upload env forwarding, with `mc`/`docker` faked.

Runs the shipped lines from the script, not a copy of them.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/build-tape.sh"
HELPERS = """set -euo pipefail
say()  { echo "$*"; }
warn() { echo "warning: $*" >&2; }
die()  { echo "error: $*" >&2; exit 1; }
"""

MC = """#!/bin/sh
echo "mc $*" >> "$FAKE_LOG"
if [ "$*" = "ls src" ] && [ -n "$FAKE_LS_ALL_ERROR" ]; then
  echo "mc: <ERROR> Unable to list folder. $FAKE_LS_ALL_ERROR" >&2
  exit 1
fi
if [ "$1 $2" = "ls src/tape" ] && [ -n "$FAKE_LS_ERROR" ]; then
  echo "mc: <ERROR> Unable to list folder. $FAKE_LS_ERROR" >&2
  exit 1
fi
"""

# Fake docker that records only the `-e NAME` values present in its own environment
# (matching real `docker run -e NAME`, which drops unexported shell variables).
FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys
forwarded = {}
args = sys.argv[1:]
i = 0
while i < len(args):
    if args[i] == "-e" and i + 1 < len(args):
        spec = args[i + 1]
        if "=" in spec:
            k, v = spec.split("=", 1)
            forwarded[k] = v
        else:
            forwarded[spec] = os.environ.get(spec, "")
        i += 2
    else:
        i += 1
with open(os.environ["DOCKER_ENV_OUT"], "w") as f:
    json.dump(forwarded, f)
"""


def part(start, end=None):
    text = SCRIPT.read_text()
    i = text.index(start)
    return text[i:] if end is None else text[i:text.index(end, i)]


def mirror(tmp_path, ls_error="", bucket="tape", ls_all_error=""):
    body = SCRIPT.read_text()
    body = body[body.index('say "mirror blobs'):]
    body = body[body.index("-ec '") + len("-ec '"):]
    body = body[:body.index("\n  '\n")]
    (tmp_path / "mc").write_text(MC)
    (tmp_path / "mc").chmod(0o755)
    log = tmp_path / "calls.log"
    log.touch()
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_LOG": str(log), "FAKE_LS_ERROR": ls_error,
           "FAKE_LS_ALL_ERROR": ls_all_error,
           "SRC_S3_ENDPOINT": "http://s3", "SRC_S3_ACCESS_KEY": "k", "SRC_S3_SECRET_KEY": "s", "SRC_S3_BUCKET": bucket}
    result = subprocess.run(["sh", "-ec", body], env=env, capture_output=True, text=True, timeout=30)
    return result, "mc mirror" in log.read_text()


def run_with_fake_docker(tmp_path, body, extra_env, fakes=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    for name, content in (fakes or {}).items():
        (bin_dir / name).write_text("#!/usr/bin/env bash\n" + content)
        (bin_dir / name).chmod(0o755)
    out = tmp_path / "docker_env.json"
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "DOCKER_ENV_OUT": str(out), **extra_env}
    result = subprocess.run(["bash", "-c", HELPERS + body], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text())


def test_a_listed_bucket_is_mirrored(tmp_path):
    result, mirrored = mirror(tmp_path)
    assert result.returncode == 0 and mirrored, result.stderr


@pytest.mark.parametrize("ls_all_error", ["", "Access Denied."])
def test_a_missing_bucket_is_a_tape_without_blobs(tmp_path, ls_all_error):
    result, mirrored = mirror(tmp_path, "Bucket `tape` does not exist.", ls_all_error=ls_all_error)
    assert result.returncode == 0 and not mirrored
    assert "not found on source" in result.stderr


def test_credentials_that_may_not_list_buckets_still_mirror_theirs(tmp_path):
    result, mirrored = mirror(tmp_path, ls_all_error="Access Denied.")
    assert result.returncode == 0 and mirrored, result.stderr


def test_a_server_that_is_not_s3_is_not_a_missing_bucket(tmp_path):
    # mc reads any 404 as a missing bucket, so a wrong port would pack a tape without blobs.
    result, mirrored = mirror(tmp_path, "Bucket `tape` does not exist.", ls_all_error="XML syntax error on line 11")
    assert result.returncode != 0 and not mirrored
    assert "does not answer as an S3 endpoint" in result.stderr and "not found" not in result.stderr


@pytest.mark.parametrize("error", ["Access Denied.", "read tcp: connection reset by peer",
                                   "The Access Key Id you provided does not exist in our records."])
def test_any_other_listing_failure_stops_the_build(tmp_path, error):
    result, mirrored = mirror(tmp_path, error)
    assert result.returncode != 0 and not mirrored
    assert error in result.stderr and "not found" not in result.stderr


def test_an_empty_bucket_name_is_refused_before_mirroring(tmp_path):
    result, mirrored = mirror(tmp_path, bucket="")
    assert result.returncode != 0 and not mirrored
    assert "SRC_S3_BUCKET" in result.stderr


@pytest.mark.parametrize("extra_env, expected", [
    ({}, {
        "SRC_S3_ENDPOINT": "http://localhost:9000",
        "SRC_S3_ACCESS_KEY": "minioadmin",
        "SRC_S3_SECRET_KEY": "minioadmin",
        "SRC_S3_BUCKET": "argus-tape",
    }),
    ({
        "CORTEX_S3_ENDPOINT": "http://minio.local:9000/",
        "CORTEX_S3_ACCESS_KEY": "cortex-key",
        "CORTEX_S3_SECRET_KEY": "cortex-secret",
        "CORTEX_S3_BUCKET": "cortex-blobs",
    }, {
        "SRC_S3_ENDPOINT": "http://minio.local:9000",
        "SRC_S3_ACCESS_KEY": "cortex-key",
        "SRC_S3_SECRET_KEY": "cortex-secret",
        "SRC_S3_BUCKET": "cortex-blobs",
    }),
])
def test_resolved_s3_settings_reach_the_mc_container(tmp_path, extra_env, expected):
    (tmp_path / "blobs").mkdir()
    body = part("# --- config", "say() ") + part("# --- 3. blobs", 'blob_count="')
    forwarded = run_with_fake_docker(tmp_path, body, {"work": str(tmp_path), **extra_env})
    for key, value in expected.items():
        assert forwarded[key] == value


def test_resolved_r2_upload_settings_reach_the_mc_container(tmp_path):
    out = tmp_path / "tape.tar.zst"
    demo_out = tmp_path / "demo-tape.tar.zst"
    out.write_bytes(b"tape")
    demo_out.write_bytes(b"demo")
    body = part("# --- 5. upload to R2")
    forwarded = run_with_fake_docker(
        tmp_path,
        body,
        {
            "MC_IMAGE": "pgsty/mc:test",
            "OUT": str(out),
            "DEMO_OUT": str(demo_out),
            "R2_ACCOUNT_ID": "acct123",
            "R2_ACCESS_KEY_ID": "r2-key",
            "R2_SECRET_ACCESS_KEY": "r2-secret",
        },
        fakes={"terraform": "echo argus-halo-tape"},
    )
    assert forwarded == {
        "R2_ENDPOINT": "https://acct123.r2.cloudflarestorage.com",
        "R2_ACCESS_KEY_ID": "r2-key",
        "R2_SECRET_ACCESS_KEY": "r2-secret",
        "R2_BUCKET": "argus-halo-tape",
        "R2_URL_EXPIRY": "168h",
    }
