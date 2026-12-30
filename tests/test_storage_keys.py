"""Storage keys reach `mc` on stdin: an argument is readable by every user on the host, in /proc."""
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
# printf, not echo: the echo of dash, which is sh on CI, interprets backslashes.
MC = r"""#!/bin/sh
printf "mc %s\n" "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "alias set") while IFS= read -r line; do printf "stdin %s\n" "$line" >> "$FAKE_LOG"; done ;;
  "share download") echo "Share: https://r2/x?sig=1" ;;
esac
"""
KEY, SECRET = "key/a:b", 'se"c\\ret $x%2F'
NAMES = {"src": ("SRC_S3_ACCESS_KEY", "SRC_S3_SECRET_KEY"), "r2": ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"),
         "core": ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD")}


def container_scripts(sources):
    """Each script the repo hands to the mc image, by the alias it sets. `sources` maps a path to its text."""
    found = {}
    for path, text in sources.items():
        for body in re.findall(r"--entrypoint sh \S+ -ec '\n(.*?)\n  '", text, re.S):
            alias = re.search(r"mc alias set (\w+)", body)
            assert alias, f"{path}: a script for the mc image sets no alias:\n" + "\n".join(body.splitlines()[:3])
            where = path, alias[1]
            assert where not in found, f"{path}: two scripts set the alias {alias[1]}, and only one would be tested"
            found[where] = body
    return found


SCRIPTS = container_scripts({path: (REPO / path).read_text() for path in
                             ("scripts/build-tape.sh", "stack/core/restore-tape.sh", "docs/runbook.md")})


def script(*lines):
    return "docker run --entrypoint sh mc -ec '\n" + "\n".join(f"    {ln}" for ln in lines) + "\n  '\n"


def test_a_script_that_sets_no_alias_is_named():
    with pytest.raises(AssertionError, match=r"(?s)x\.sh: .*sets no alias.*mc ls r2"):
        container_scripts({"x.sh": script("mc ls r2")})


def test_a_second_script_for_an_alias_does_not_replace_the_first():
    with pytest.raises(AssertionError, match=r"x\.sh: two scripts set the alias r2"):
        container_scripts({"x.sh": script("mc alias set r2 a") + script("mc alias set r2 b")})


def test_every_alias_the_repo_sets_is_covered():
    assert set(SCRIPTS) == {("scripts/build-tape.sh", "src"), ("scripts/build-tape.sh", "r2"),
                            ("stack/core/restore-tape.sh", "core"), ("docs/runbook.md", "r2")}


@pytest.mark.parametrize("where", sorted(SCRIPTS), ids="-".join)
def test_the_keys_go_in_on_stdin_and_not_as_arguments(tmp_path, where):
    (tmp_path / "mc").write_text(MC)
    (tmp_path / "mc").chmod(0o755)
    log = tmp_path / "calls.log"
    key, secret = NAMES[where[1]]
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_LOG": str(log), key: KEY, secret: SECRET,
           "SRC_S3_ENDPOINT": "http://s3", "SRC_S3_BUCKET": "b", "R2_ENDPOINT": "https://r2", "R2_BUCKET": "b",
           "R2_URL_EXPIRY": "168h", "R2_ACCOUNT_ID": "acct", "BUCKET": "b", "S3_BUCKET": "b"}
    done = subprocess.run(["sh", "-ec", SCRIPTS[where]], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    lines = log.read_text().splitlines()
    assert lines[1:3] == [f"stdin {KEY}", f"stdin {SECRET}"]
    argv = "\n".join(ln for ln in lines if ln.startswith("mc "))
    assert KEY not in argv and SECRET not in argv


def test_git_ignores_the_tape_archives():
    names = ["tape.tar.zst", "demo-tape.tar.zst", "tape-urls.env"]
    done = subprocess.run(["git", "check-ignore", *names], cwd=REPO, capture_output=True, text=True, timeout=30)
    assert done.stdout.split() == names
