"""stack/core/restore-tape.sh and stack/demo/restore-seed.sh, run against a temporary root.

The real scripts with their /opt/argus and /srv/argus paths moved under tmp_path, and the commands that reach
a network or a store replaced on PATH. The fake `curl` serves the tape and Qdrant's answers.
"""
import fcntl
import os
import subprocess
import time
from pathlib import Path

import pytest

STACK = Path(__file__).resolve().parent.parent / "stack"

CURL = """#!/usr/bin/env bash
out=""; url=""
echo "curl-argv $*" >> "$FAKE_LOG"
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -K) url="$(sed -n 's/^url = "\\(.*\\)"$/\\1/p')"; shift ;;  # only `-K -` is used
    http*) url="$1" ;;
  esac
  shift
done
echo "curl $url" >> "$FAKE_LOG"
case "$url" in
  http://tape/*) cp "$FAKE_TAPE" "$out"; printf 200 ;;
  *:6333/) [ -n "$FAKE_QDRANT" ] || exit 22; printf '%s' "$FAKE_QDRANT" ;;
esac
"""

# Reads its script to the end when it comes on stdin, as psql does: exiting first
# kills the writer with SIGPIPE now and then, which pipefail reports as a failure.
PSQL = """#!/usr/bin/env bash
echo "psql $* PGPASSWORD=${PGPASSWORD:-}" >> "$FAKE_LOG"
[ "${!#}" != - ] || cat > /dev/null
"""


class Host:
    def __init__(self, tmp):
        self.opt, self.srv, self.log = tmp / "opt", tmp / "srv", tmp / "calls.log"
        self.src, self.bin, self.tape = tmp / "src", tmp / "bin", tmp / "tape.tar.zst"
        for d in (self.opt / "data", self.srv, self.src, self.bin):
            d.mkdir(parents=True)
        self.log.touch()
        (self.opt / ".env").write_text(
            "PRIVATE_IP=127.0.0.1\nPOSTGRES_PASSWORD=x\nLENS_REPLAY_DB_PASSWORD=rolepw\nS3_BUCKET=b\n")
        (self.opt / "stack").mkdir()
        for name in ("lens-replay-role.sh", "lens-replay-role.sql"):
            text = (STACK / "core" / name).read_text().replace("/opt/argus", str(self.opt))
            (self.opt / "stack" / name).write_text(text)
            (self.opt / "stack" / name).chmod(0o755)
        (self.opt / "deploy.env").write_text("TAPE_DUMP_URL=http://tape/x\n")
        for name in ("pg_isready", "docker"):
            self.fake(name, f'#!/usr/bin/env bash\necho "{name} $*" >> "$FAKE_LOG"\n')
        self.fake("psql", PSQL)
        self.fake("curl", CURL)
        self.fake("zstd", "#!/usr/bin/env bash\nexec cat\n")  # tar --zstd runs it; a plain tar needs no zstd installed

    def fake(self, name, body):
        (self.bin / name).write_text(body)
        (self.bin / name).chmod(0o755)

    def pack(self, files):
        src = self.src / str(len(list(self.src.iterdir())))
        for name, text in files.items():
            (src / name).parent.mkdir(parents=True, exist_ok=True)
            (src / name).write_text(text)
        subprocess.run(["tar", "-cf", str(self.tape), "-C", str(src), *os.listdir(src)], check=True)

    def command(self, script, **env):
        text = (STACK / script).read_text().replace("/opt/argus", str(self.opt)).replace("/srv/argus", str(self.srv))
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "FAKE_LOG": str(self.log), "FAKE_TAPE": str(self.tape),
               "FAKE_QDRANT": "", **env}
        return ["bash", "-c", text], env

    def run(self, script, **env):
        argv, env = self.command(script, **env)
        return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)

    def files(self, tier):
        return sorted(str(p.relative_to(self.srv / tier)) for p in (self.srv / tier).rglob("*") if p.is_file())


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def restore_tape(host, qdrant, manifest="qdrant_version=1.18.3\n"):
    host.pack({"MANIFEST": manifest, "lineage.sql": "", "blobs/x": ""})
    result = host.run("core/restore-tape.sh", FAKE_QDRANT=qdrant)
    return result, "psql" in host.log.read_text(), (host.opt / "data/.tape-restored").exists()


@pytest.mark.parametrize("qdrant", [
    '{"title":"qdrant","version":"1.18.0","commit":"x"}',
    '{\n  "title": "qdrant",\n  "version": "1.18.0"\n}',
])
def test_a_tape_of_the_live_qdrant_minor_is_restored(host, qdrant):
    result, seeded, marked = restore_tape(host, qdrant)
    assert result.returncode == 0, result.stderr
    assert seeded and marked


@pytest.mark.parametrize("qdrant", [
    "",  # the request fails
    "<html>not qdrant</html>",
    '{"version":""}',
    '{"title": "qdrant", "version": "1.17.0"}',
    '{"title":"qdrant","version":"1.17.0"}',
])
def test_a_qdrant_minor_that_differs_or_cannot_be_read_restores_nothing(host, qdrant):
    result, seeded, marked = restore_tape(host, qdrant)
    assert result.returncode == 1
    assert "Qdrant" in result.stderr
    assert not seeded and not marked


def test_a_restore_gives_the_replay_role_its_grants_back(host):
    # The dump drops and recreates the tables, and a grant goes with its table.
    host.fake("psql", '#!/usr/bin/env bash\necho "psql $*" >> "$FAKE_LOG"\n[ "${!#}" = - ] && cat >> "$FAKE_LOG"\ntrue\n')
    result, _, marked = restore_tape(host, '{"version":"1.18.0"}')
    assert result.returncode == 0 and marked, result.stderr
    log = host.log.read_text()
    assert log.index("lineage.sql") < log.index("\\set lens_password 'rolepw'") < log.index("GRANT SELECT")
    assert not any("rolepw" in line for line in log.splitlines() if line.startswith("psql "))


def test_an_older_tape_without_a_qdrant_version_restores_with_a_warning(host):
    result, seeded, marked = restore_tape(host, "", manifest="blobs=0\n")
    assert result.returncode == 0, result.stderr
    assert "unchecked" in result.stderr
    assert seeded and marked


OLD = {"demo/quarry/quarry.db": "old", "demo/quarry/quarry.db-wal": "old", "demo/atlas/old/job.json": "old",
       "demo/proof/runs/.hidden": "old"}
NEW = {"demo/quarry/quarry.db": "new", "demo/samples/a.jpg": "new"}


def test_a_forced_re_seed_replaces_the_old_seed(host):
    host.pack(OLD)
    assert host.run("demo/restore-seed.sh").returncode == 0
    inode = (host.srv / "quarry").stat().st_ino
    host.pack(NEW)
    result = host.run("demo/restore-seed.sh", SEED_FORCE="1")
    assert result.returncode == 0, result.stderr
    assert host.files("quarry") == ["quarry.db"]
    assert (host.srv / "quarry/quarry.db").read_text() == "new"
    assert host.files("samples") == ["a.jpg"]
    assert host.files("atlas") == host.files("proof") == []
    assert (host.srv / "proof/runs").is_dir()
    assert (host.srv / "quarry").stat().st_ino == inode  # containers bind this directory


def test_an_unforced_seed_deletes_nothing(host):
    (host.srv / "samples").mkdir()
    (host.srv / "samples/mine.jpg").write_text("mine")
    host.pack(NEW)
    assert host.run("demo/restore-seed.sh").returncode == 0
    assert host.files("samples") == ["a.jpg", "mine.jpg"]
    host.pack(OLD)
    assert host.run("demo/restore-seed.sh").returncode == 0  # marked: a no-op
    assert (host.srv / "quarry/quarry.db").read_text() == "new"


@pytest.mark.parametrize("bad", ["not a tape", None])
def test_a_forced_re_seed_from_an_unusable_tape_keeps_the_old_seed(host, bad):
    host.pack(NEW)
    assert host.run("demo/restore-seed.sh").returncode == 0
    if bad:
        host.tape.write_text(bad)
    else:
        host.pack({"MANIFEST": "core only"})
    result = host.run("demo/restore-seed.sh", SEED_FORCE="1")
    if not bad:  # forced onto a core-only tape: refused, not reported as a restore
        assert result.returncode != 0 and "refusing" in result.stderr, result.stderr
    assert host.files("quarry") == ["quarry.db"]
    assert (host.srv / "quarry/quarry.db").read_text() == "new"


def test_a_demo_subtree_is_found_in_a_listing_larger_than_a_pipe_buffer(host):
    # demo/ first, then ~200 KiB of names: a `printf | grep -q` check dies of SIGPIPE here under pipefail.
    host.pack({"demo/samples/a.jpg": "new", **{f"blobs/{i:05d}-{'x' * 32}": "" for i in range(5000)}})
    src = sorted(host.src.iterdir())[-1]
    subprocess.run(["tar", "-cf", str(host.tape), "-C", str(src), "demo", "blobs"], check=True)
    result = host.run("demo/restore-seed.sh")
    assert result.returncode == 0, result.stderr
    assert "no demo/ subtree" not in result.stderr
    assert host.files("samples") == ["a.jpg"]


def test_the_lineage_load_keeps_the_password_off_the_command_line_and_is_all_or_nothing(host):
    (host.opt / ".env").write_text("PRIVATE_IP=127.0.0.1\nPOSTGRES_PASSWORD=s3cret-pw\nLENS_REPLAY_DB_PASSWORD=rolepw\nS3_BUCKET=b\n")
    result, seeded, _ = restore_tape(host, '{"version":"1.18.0"}')
    assert result.returncode == 0, result.stderr
    call = next(line for line in host.log.read_text().splitlines() if line.startswith("psql "))
    args, env = call.split(" PGPASSWORD=")
    assert "s3cret-pw" not in args and env == "s3cret-pw"
    assert "--single-transaction" in args.split()


SCRIPTS = ["core/restore-tape.sh", "demo/restore-seed.sh"]
QDRANT = '{"version":"1.18.0"}'


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_tape_url_is_not_on_curls_command_line(host, script):
    # The presigned URL is a bearer credential, and any local user can read argv in /proc.
    host.pack({"MANIFEST": "qdrant_version=1.18.3\n", "lineage.sql": "", "blobs/x": "", "demo/samples/a.jpg": "a"})
    url = "http://tape/x?X-Amz-Signature=5ecret&X-Amz-Expires=604800"
    result = host.run(script, FAKE_QDRANT=QDRANT, TAPE_DUMP_URL=url)
    assert result.returncode == 0, result.stderr
    log = host.log.read_text().splitlines()
    assert f"curl {url}" in log  # it did fetch that URL
    assert not any("5ecret" in line for line in log if line.startswith("curl-argv"))


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_restore_by_hand_waits_for_a_running_argus_update(host, script):
    host.pack({"MANIFEST": "qdrant_version=1.18.3\n", "lineage.sql": "", "blobs/x": "", "demo/samples/a.jpg": "a"})
    argv, env = host.command(script, FAKE_QDRANT=QDRANT)
    with open(host.opt / ".argus-update.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            time.sleep(1)
            assert proc.poll() is None and "curl" not in host.log.read_text()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            out, err = proc.communicate(timeout=30)
    assert proc.returncode == 0 and "waiting for another" in out, err
    assert "curl http://tape/x" in host.log.read_text()


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_restore_run_by_argus_update_does_not_wait_for_its_own_lock(host, script):
    host.pack({"MANIFEST": "qdrant_version=1.18.3\n", "lineage.sql": "", "blobs/x": "", "demo/samples/a.jpg": "a"})
    argv, env = host.command(script, FAKE_QDRANT=QDRANT)
    # As argus-update does it: take the lock on fd 9, then run the script as a child.
    held = 'exec 9>"$1"; flock 9; shift; "$@"; exit $?'
    result = subprocess.run(["bash", "-c", held, "argus-update", str(host.opt / ".argus-update.lock"), *argv],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "waiting" not in result.stdout, result.stderr


def interrupted(host):
    """A restore that filled Postgres and Qdrant, then failed on the blobs."""
    host.pack({"MANIFEST": "qdrant_version=1.18.3\n", "lineage.sql": "", "qdrant/images.snapshot": "", "blobs/x": ""})
    host.fake("docker", "#!/usr/bin/env bash\nexit 1\n")
    result = host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT)
    assert result.returncode != 0 and not (host.opt / "data/.tape-restored").exists()
    assert loads(host) == (1, 1)
    host.log.write_text("")
    host.fake("docker", '#!/usr/bin/env bash\necho "docker $*" >> "$FAKE_LOG"\n')


def loads(host):
    log = host.log.read_text().splitlines()
    return (sum(ln.startswith("psql ") and "lineage.sql" in ln for ln in log),
            sum(ln.startswith("curl http") and "/snapshots/upload" in ln for ln in log))


def test_finishing_an_interrupted_restore_keeps_the_stores_it_already_filled(host):
    interrupted(host)
    result = host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT)
    assert result.returncode == 0, result.stderr
    assert loads(host) == (0, 0) and "docker run" in host.log.read_text()
    assert (host.opt / "data/.tape-restored").exists()
    assert not (host.opt / "data/.tape-restore-progress").exists()


def test_a_different_tape_replaces_a_partly_restored_store_only_when_forced(host):
    interrupted(host)
    host.pack({"MANIFEST": "qdrant_version=1.18.3\nblobs=2\n", "lineage.sql": "", "qdrant/images.snapshot": "", "blobs/y": ""})
    refused = host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT)
    assert refused.returncode != 0 and "TAPE_FORCE=1" in refused.stderr
    assert loads(host) == (0, 0) and "docker" not in host.log.read_text()
    forced = host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT, TAPE_FORCE="1")
    assert forced.returncode == 0, forced.stderr
    assert loads(host) == (1, 1)


def test_a_failed_lineage_load_is_not_recorded(host):
    host.pack({"MANIFEST": "qdrant_version=1.18.3\n", "lineage.sql": "", "blobs/x": ""})
    host.fake("psql", "#!/usr/bin/env bash\nexit 1\n")
    assert host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT).returncode != 0
    assert not (host.opt / "data/.tape-restore-progress").exists()


def test_an_expired_url_partway_through_does_not_advise_overwriting_the_tape(host):
    interrupted(host)
    host.fake("curl", "#!/usr/bin/env bash\nprintf 403\n")
    result = host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT)
    assert result.returncode != 0 and "Do NOT run 'make tape'" in result.stderr
    (host.opt / "data/.tape-restore-progress").unlink()
    assert "Rebuild with 'make tape'" in host.run("core/restore-tape.sh", FAKE_QDRANT=QDRANT).stderr
