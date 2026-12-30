"""stack/<tier>/metadata-guard.sh: containers must not reach the metadata service, which serves user_data."""
import os
import re
import subprocess
from pathlib import Path

import pytest

STACK = Path(__file__).resolve().parent.parent / "stack"
TIERS = ("core", "demo")
# The guard as a command, not as an argument (`chmod +x metadata-guard.sh`) or part of another name.
GUARD = re.compile(r"(?:^|[;&|(]|\b(?:bash|sh|sudo|exec|then)\s)\s*(?:\S*/)?metadata-guard\.sh(?![\w.-])", re.M)
LAUNCH = re.compile(r"\bdocker(?:-compose)?\b.*\b(?:run|up|start|restart|create)\b")

IPTABLES = """#!/usr/bin/env bash
echo "${0##*/} $*" >> "$FAKE_LOG"
case " $* " in *" -C "*) [ "$RULE_EXISTS" = 1 ] ;; esac
"""


def install(tmp_path):
    """Run the guard with /etc/systemd/system moved under tmp_path; return the unit it wrote and the calls it made."""
    log = tmp_path / "calls.log"
    log.touch()
    for name, body in (("systemctl", '#!/usr/bin/env bash\necho "systemctl $*" >> "$FAKE_LOG"\n'),
                       ("iptables", IPTABLES), ("ip6tables", IPTABLES)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    text = (STACK / "core/metadata-guard.sh").read_text().replace("/etc/systemd/system", str(tmp_path))
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_LOG": str(log)}
    subprocess.run(["bash", "-c", text], env=env, check=True, capture_output=True, text=True, timeout=30)
    return (tmp_path / "argus-metadata-guard.service").read_text(), log, env


def test_both_tiers_ship_the_same_guard():
    assert (STACK / "core/metadata-guard.sh").read_bytes() == (STACK / "demo/metadata-guard.sh").read_bytes()


def guard_comes_first(script):
    """Whether the script runs the guard before the first command that could start a container."""
    code = re.sub(r"(^|\s)#.*", r"\1", script, flags=re.M).replace("\\\n", " ")
    guard, launch = GUARD.search(code), LAUNCH.search(code)
    assert guard, "the script never runs metadata-guard.sh"
    assert launch, "the script starts no container"
    return guard.start() < launch.start()


@pytest.mark.parametrize("tier", TIERS)
def test_the_guard_runs_before_any_container_starts(tier):
    assert guard_comes_first((STACK / tier / "apply.sh").read_text())


@pytest.mark.parametrize("launch", [
    "docker run x", "sudo docker run x", "docker-compose up -d", "./setup.sh && docker run x", 'id="$(docker run x)"',
    "docker start x", "docker container run x", "docker compose create", "docker compose -p argus \\\n  up -d",
])
def test_a_container_started_before_the_guard_is_noticed(launch):
    later = "docker compose -f compose.yaml up -d\n"
    assert not guard_comes_first(f"{launch}\n./metadata-guard.sh\n{later}")
    assert guard_comes_first(f"# {launch.splitlines()[0]}\n./metadata-guard.sh\n{launch}\n{later}")


@pytest.mark.parametrize("call", ["bash ./metadata-guard.sh", "./metadata-guard.sh --strict", "./metadata-guard.sh || exit 1",
                                  "cd /opt && ./metadata-guard.sh", "  /opt/argus/stack/metadata-guard.sh"])
def test_any_way_of_running_the_guard_counts(call):
    assert guard_comes_first(f"{call}\ndocker compose up -d\n")


@pytest.mark.parametrize("line", ["", "# ./metadata-guard.sh", "chmod +x ./metadata-guard.sh", "./metadata-guard.sh.bak"])
def test_a_script_that_does_not_run_the_guard_is_named_as_such(line):
    with pytest.raises(AssertionError, match="never runs metadata-guard.sh"):
        guard_comes_first(f"{line}\ndocker compose up -d\n")


@pytest.mark.parametrize("tier", TIERS)
def test_no_script_starts_a_container_on_the_hosts_network(tier):
    # The guard lets root through there, and most images run as root.
    for script in (STACK / tier).glob("*.sh"):
        code = "\n".join(ln for ln in script.read_text().splitlines() if not ln.lstrip().startswith("#"))
        assert not re.search(r"--net(work)?[ =]host\b", code), script.name


def test_the_unit_runs_before_docker_on_every_boot(tmp_path):
    unit, log, _ = install(tmp_path)
    assert "Before=docker.service" in unit and "WantedBy=multi-user.target" in unit
    calls = log.read_text()
    assert "systemctl enable argus-metadata-guard.service" in calls
    assert "systemctl restart argus-metadata-guard.service" in calls


@pytest.mark.parametrize(("exists", "added"), [("0", 1), ("1", 0)])
def test_the_rule_drops_the_metadata_address_and_is_added_once(tmp_path, exists, added):
    unit, log, env = install(tmp_path)
    for command in re.findall(r"^ExecStart=/bin/sh -c '(.*)'$", unit, re.M):
        subprocess.run(["sh", "-c", command], env={**env, "RULE_EXISTS": exists}, check=True, timeout=30)
    # Containers on a bridge arrive through PREROUTING; one on the host's network sends through OUTPUT, as root does.
    for rule in ("iptables -w -t raw -I PREROUTING -d 169.254.169.254 -j DROP",
                 "iptables -w -t raw -I OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j DROP",
                 "ip6tables -w -t raw -I OUTPUT -d fe80::a9fe:a9fe -p tcp -m owner ! --uid-owner 0 -j DROP"):
        calls = log.read_text().splitlines()
        assert sum(rule.replace(" -I ", " -C ") in ln for ln in calls) == 1, "the unit never looked for the rule"
        assert sum(rule in ln for ln in calls) == added
