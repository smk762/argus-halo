"""scripts/smoke-demo.py tears down what it started and fails a check rather than crash.

No docker here: subprocess.run, build and the probes are replaced, so this runs anywhere with pytest.
"""
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "smoke-demo.py"


@pytest.fixture
def smoke(monkeypatch, tmp_path):
    if importlib.util.find_spec("yaml") is None:  # only build() needs it, and build() is replaced below
        monkeypatch.setitem(sys.modules, "yaml", types.ModuleType("yaml"))
    spec = importlib.util.spec_from_file_location("smoke_demo", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    work = tmp_path / "halo-smoke-x"
    monkeypatch.setattr(mod.tempfile, "mkdtemp", lambda **kw: (work.mkdir(), str(work))[1])

    def build(w):
        (w / "smoke.env").write_text("ARGUS_OPENAI_COMPAT_API_KEY=smoke-caption-key\n")
        (w / "compose.yaml").write_text("services: {}\n")
        return w / "compose.yaml"

    mod.real_build = mod.build
    monkeypatch.setattr(mod, "build", build)
    monkeypatch.setattr(mod, "call", lambda *a, **kw: (200, "", {}))
    monkeypatch.setattr(mod, "probe", lambda: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    mod.calls = []
    mod.work = work
    mod.fail_on = None
    mod.fail_after_up = False  # fail only once `up` has run: the teardown, not the clearing `down` before it
    mod.ps_out = "abc123\n"

    def run(cmd, check=False, **kw):
        mod.calls.append(cmd)
        if mod.fail_on and mod.fail_on in cmd and (not mod.fail_after_up or "up" in verbs(mod)):
            if not check:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
            raise subprocess.CalledProcessError(1, cmd)
        if cmd[:2] == ["docker", "inspect"] and len(cmd) <= 4:
            raise subprocess.CalledProcessError(1, cmd, stderr='"docker inspect" requires at least 1 argument.')
        out = mod.ps_out if "ps" in cmd else "[]"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(mod.subprocess, "run", run)
    monkeypatch.setattr(mod.sys, "argv", ["smoke-demo.py"])
    return mod


def verbs(mod):
    return [c[c.index("-f") + 2] for c in mod.calls if "compose" in c]


def test_a_failed_up_still_tears_down_and_removes_the_work_dir(smoke):
    smoke.fail_on = "up"
    with pytest.raises(subprocess.CalledProcessError):
        smoke.main()
    assert "down" in verbs(smoke)
    assert not smoke.work.exists()


def test_teardown_is_down_with_volumes_not_stop(smoke):
    assert smoke.main() == 0
    down = [c for c in smoke.calls if "down" in c]
    assert down and {"-v", "--remove-orphans"} <= set(down[0])
    assert "stop" not in verbs(smoke)
    assert not smoke.work.exists(), "smoke.env left on disk"


def test_keep_leaves_the_stack_and_its_work_dir(smoke, monkeypatch):
    monkeypatch.setattr(smoke.sys, "argv", ["smoke-demo.py", "--keep"])
    assert smoke.main() == 0
    assert "stop" not in verbs(smoke)
    assert "down" not in verbs(smoke)[verbs(smoke).index("up"):], "torn down despite --keep"
    assert (smoke.work / "smoke.env").exists()


def test_a_stack_left_by_an_earlier_keep_run_is_cleared_not_reused(smoke):
    assert smoke.main() == 0
    first = verbs(smoke).index("down")
    assert first < verbs(smoke).index("up")
    cleared = [c for c in smoke.calls if "down" in c][0]
    assert {"-p", "halo-smoke", "-v", "--remove-orphans"} <= set(cleared)


def test_a_stack_that_cannot_be_cleared_is_not_reused(smoke):
    smoke.fail_on = "down"
    with pytest.raises(subprocess.CalledProcessError):
        smoke.main()
    assert "up" not in verbs(smoke)
    assert not smoke.work.exists()


def test_a_service_with_no_containers_is_a_failed_check_not_a_crash(smoke):
    smoke.ps_out = ""
    smoke.secrets(lambda *a, **kw: smoke.subprocess.run(["docker", "compose", "-f", "x", *a], **kw))
    assert "frontend is running" in smoke.failures
    assert len([f for f in smoke.failures if f.endswith("is running")]) == 8


def test_a_service_token_outside_its_service_and_caddy_fails(smoke, monkeypatch):
    run = smoke.subprocess.run
    leaked = '["ARGUS_LENS_API_TOKEN=%s"]' % smoke.TOKENS["lens"]

    def inspect(cmd, **kw):
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=leaked, stderr="")
        return run(cmd, **kw)

    monkeypatch.setattr(smoke.subprocess, "run", inspect)
    smoke.secrets(lambda *a, **kw: smoke.subprocess.run(["docker", "compose", "-f", "x", *a], **kw))
    flagged = sorted(f.split()[0] for f in smoke.failures if f.endswith("lens's token"))
    assert flagged == ["atlas", "curator", "forge", "frontend", "proof", "quarry"]


def test_a_failed_teardown_does_not_mask_the_result(smoke, capsys):
    smoke.fail_on, smoke.fail_after_up = "down", True
    assert smoke.main() == 0
    assert "teardown failed" in capsys.readouterr().out
    assert not smoke.work.exists()


def test_smoke_env_is_private(smoke, tmp_path):
    pytest.importorskip("yaml")
    smoke.real_build(tmp_path)
    assert (tmp_path / "smoke.env").stat().st_mode & 0o077 == 0


def test_fetch_refuses_a_non_http_url(smoke, monkeypatch):
    opened = []
    monkeypatch.setattr(smoke.urllib.request, "urlopen", lambda *a, **kw: opened.append(a))
    with pytest.raises(ValueError):
        smoke.fetch("file:///etc/passwd", "GET", {}, None)
    assert not opened
