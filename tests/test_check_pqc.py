"""scripts/check-pqc.py: a check it could not make is never reported as passed, or left out."""
import importlib.util
import io
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/check-pqc.py"

ALERT = "00:error:0A00042E:SSL routines:ssl3_read_bytes:tlsv1 alert protocol version:ssl/record/rec_layer_s3.c:923:"
NO_DNS = "00:error:10080002:BIO routines:BIO_lookup_ex:system lib:bio_addr.c:772:Name or service not known\nconnect:errno=22"
REFUSED_TCP = "00:error:8000006F:system library:BIO_connect:Connection refused:bio_sock2.c:183:\nconnect:errno=111"


@pytest.fixture
def pqc():
    spec = importlib.util.spec_from_file_location("check_pqc_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def openssl(monkeypatch, pqc, answer):
    """Replace the openssl process. `answer` maps its arguments to (returncode, stderr), or raises."""
    def run(cmd, **kw):
        code, err = answer(cmd)
        return subprocess.CompletedProcess(cmd, code, stdout=b"", stderr=err.encode())
    monkeypatch.setattr(pqc.subprocess, "run", run)


def test_a_version_the_edge_turns_down_is_refused(pqc, monkeypatch, capsys):
    openssl(monkeypatch, pqc, lambda cmd: (0, "") if "-groups" in cmd else (1, ALERT))
    pqc.check_edge_live("edge.test", "1.3")
    assert pqc.results == ["ok"] * 4, capsys.readouterr().out


@pytest.mark.parametrize("error", [NO_DNS, REFUSED_TCP, ""])
def test_an_edge_that_was_not_reached_refused_nothing(pqc, monkeypatch, capsys, error):
    openssl(monkeypatch, pqc, lambda cmd: (1, error))
    pqc.check_edge_live("edge.test", "1.3")
    assert pqc.results == ["FAIL"] * 4, capsys.readouterr().out


def test_a_version_the_edge_accepts_fails(pqc, monkeypatch):
    openssl(monkeypatch, pqc, lambda cmd: (0, ""))
    pqc.check_edge_live("edge.test", "1.3")
    assert pqc.results == ["ok"] + ["FAIL"] * 3


def test_a_host_that_never_answers_is_a_failed_check_not_a_crash(pqc, monkeypatch, capsys):
    def stall(cmd):
        raise subprocess.TimeoutExpired(cmd, 20)
    openssl(monkeypatch, pqc, stall)
    pqc.check_edge_live("edge.test", "1.3")
    assert pqc.results == ["FAIL"] * 4
    assert "no answer within" in capsys.readouterr().out


def test_a_dropped_connection_is_named_as_the_reason(pqc):
    assert pqc.failure("CONNECTED(00000003)\n---\nConnecting to 192.0.2.1\nwrite:errno=104\n") == "write:errno=104"


def test_a_local_caddy_that_never_answers_is_given_up_on(pqc, monkeypatch, capsys):
    now = [0.0]
    monkeypatch.setattr(pqc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pqc.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))

    def run(cmd, **kw):
        if cmd[0] == "openssl":
            now[0] += pqc.S_CLIENT_TIMEOUT
            raise subprocess.TimeoutExpired(cmd, pqc.S_CLIENT_TIMEOUT)
        return subprocess.CompletedProcess(cmd, 0, stdout="127.0.0.1:1", stderr="")
    monkeypatch.setattr(pqc.subprocess, "run", run)
    pqc.check_origin_image()
    assert pqc.results == ["FAIL"] and now[0] < 60
    assert "gave no TLS answer" in capsys.readouterr().out


@pytest.mark.parametrize("body, message", [
    (b"<html>502 Bad Gateway</html>", "HTTP 502: Bad Gateway"),
    (b"\xff\xfe", "HTTP 502: Bad Gateway"),
    (b"[]", "HTTP 502: Bad Gateway"),
    (b'{"errors": []}', "HTTP 502: Bad Gateway"),
    (b'{"errors": [{"message": "Invalid token"}]}', "HTTP 502: Invalid token"),
])
def test_an_api_error_keeps_its_status_whatever_the_body(pqc, monkeypatch, body, message):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, io.BytesIO(body))
    monkeypatch.setattr(pqc.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError) as error:
        pqc.cf_get("t", "/zones")
    assert str(error.value) == message


def test_a_live_probe_that_cannot_run_is_reported_as_skipped(pqc, monkeypatch, capsys):
    monkeypatch.setattr(pqc.shutil, "which", lambda name: None)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["check-pqc.py", "--host", "edge.test"])
    with pytest.raises(SystemExit) as done:
        pqc.main()
    out = capsys.readouterr().out
    assert done.value.code == 0
    assert "skip  edge, live: needs OpenSSL 3.5+" in out
