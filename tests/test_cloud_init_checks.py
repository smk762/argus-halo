"""Checks lifted out of scripts/check-cloud-init.sh and run against altered inputs.

Each test runs the shipped lines, not a copy, so it fails when the script's own check does.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check-cloud-init.sh"
HELPERS = """
say()  { echo "$*"; }
warn() { echo "warning: $*" >&2; }
die()  { echo "error: $*" >&2; exit 1; }
"""


def between(start, end):
    text = SCRIPT.read_text()
    body = text[text.index(start):]
    return body[:body.index(end) + len(end)]


def heredoc(opener):
    """The Python block the script feeds to `opener`."""
    text = SCRIPT.read_text()
    body = text[text.index(opener) + len(opener):]
    return body[:body.index("\nPY\n")]


def run_python(code, *args):
    pytest.importorskip("yaml")
    return subprocess.run([sys.executable, "-c", code, *map(str, args)], capture_output=True, text=True, timeout=60)


def interpolation(tmp_path, line):
    """The interpolation check over a stack whose core compose file carries `line`."""
    for tier in ("core", "demo"):
        (tmp_path / "stack" / tier).mkdir(parents=True)
        (tmp_path / "stack" / tier / "compose.yaml").write_text("services: {}\n")
        (tmp_path / f"{tier}--.env").write_text("DEFINED=1\n")
        (tmp_path / f"{tier}--deploy.env").write_text("")
    (tmp_path / "stack/core/prometheus.yml.tpl").write_text("global: {}\n")
    (tmp_path / "stack/core/compose.yaml").write_text(f"services: {{}}\nx-test: '{line}'\n")
    return run_python(heredoc('python3 - "$repo" "$work" <<\'PY\'\n'), tmp_path, tmp_path)


@pytest.mark.parametrize("line", ["$MISSING", "a-$MISSING/b", "${MISSING}", "${MISSING:?must be set}", "$$$MISSING"])
def test_an_undefined_variable_fails_in_every_form_compose_expands(tmp_path, line):
    result = interpolation(tmp_path, line)
    assert result.returncode != 0 and "MISSING" in result.stderr


@pytest.mark.parametrize("line", ["$DEFINED ${DEFINED} ${DEFINED:?m}", "$$MISSING", "$${MISSING}", "${MISSING:-x}"])
def test_defined_escaped_and_defaulted_references_pass(tmp_path, line):
    result = interpolation(tmp_path, line)
    assert result.returncode == 0, result.stderr


def frontend_urls(tmp_path, extra=""):
    compose = (ROOT / "stack/demo/compose.yaml").read_text()
    known = "      - ARGUS_CURATOR_BROWSER_URL=/api/curator\n"
    assert compose.count(known) == 1
    path = tmp_path / "compose.yaml"
    path.write_text(compose.replace(known, known + extra))
    code = heredoc('python3 - "$repo/stack/demo/compose.yaml" "$caddyfile" <<\'PY\'\n')
    return run_python(code, path, ROOT / "stack/demo/Caddyfile")


def test_the_shipped_frontend_urls_pass(tmp_path):
    result = frontend_urls(tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("key", ["ARGUS_LENS_URL", "ARGUS_LENS_REPLAY_URL"])
def test_a_server_side_peer_name_on_the_frontend_is_refused(tmp_path, key):
    result = frontend_urls(tmp_path, f"      - {key}=/api/lens\n")
    assert result.returncode != 0 and f"frontend sets {key}" in result.stderr


@pytest.mark.parametrize("path", [".env", "stack/core/.env", "stack/demo/smoke.env", "prod.tfvars"])
def test_a_tracked_secret_file_is_refused_in_any_directory(tmp_path, path):
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text("KEY=x\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", path], check=True, timeout=60)
    check = between('tracked="$(git', "\n") + between('[ -z "$tracked" ]', "\n")
    result = subprocess.run(["bash", "-c", HELPERS + 'repo="$1"\n' + check, "bash", str(tmp_path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode != 0 and path in result.stderr


def pullable(token_answer, manifest_code):
    """The pullability loop for one image, with curl answering the token and manifest requests."""
    curl = """
curl() {
  case "$*" in
    */manifests/*) printf '%s' "$MANIFEST" ;;
    *"%{http_code}"*) printf '%s' "$TOKEN" ;;
    *) case "$TOKEN" in *200) printf '%s' "${TOKEN%???}" ;; *) return 22 ;; esac ;;
  esac
}
images="ghcr.io/smk762/argus-lens:9.9.9"
"""
    loop = between("image_ref() {", 'done <<< "$images"\n')
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + HELPERS + curl + loop], capture_output=True, text=True,
                          timeout=60, env={"PATH": "/usr/bin:/bin", "TOKEN": token_answer, "MANIFEST": manifest_code})


GRANTED = '{"token":"t"}\n200'


@pytest.mark.parametrize("code", ["401", "403", "404"])
def test_a_refused_manifest_fails(code):
    result = pullable(GRANTED, code)
    assert result.returncode != 0 and "NOT pullable" in result.stderr


def test_a_refused_pull_token_fails():
    # ghcr.io answers 403 to the token request when the repository does not exist.
    result = pullable('{"errors":[{"code":"DENIED"}]}\n403', "403")
    assert result.returncode != 0 and "NOT pullable" in result.stderr


@pytest.mark.parametrize(("token", "code"), [
    (GRANTED, "000"), (GRANTED, "503"), (GRANTED, "429"), ("\n000", "000"), ("busy\n503", "000"),
])
def test_a_registry_that_does_not_answer_is_skipped(token, code):
    result = pullable(token, code)
    assert result.returncode == 0 and "warning" in result.stderr


def test_an_answered_manifest_is_pullable():
    result = pullable(GRANTED, "200")
    assert result.returncode == 0 and "pullable" in result.stdout


def posture(tmp_path, old="", new=""):
    """The declared-posture check, over the shipped stack with one edit to the demo compose file."""
    shutil.copytree(ROOT / "stack", tmp_path / "stack")
    path = tmp_path / "stack/demo/compose.yaml"
    compose = path.read_text()
    assert old in compose
    path.write_text(compose.replace(old, new, 1))
    return run_python(heredoc('python3 - "$repo" "$caddyfile" <<\'PY\'\n'), tmp_path, ROOT / "stack/demo/Caddyfile")


@pytest.mark.parametrize("line", ["", '    user: "0:65533"\n', "    user: root\n", "    user: nobody\n",
                                  '    user: "65533:65533"\n    cap_add: [NET_RAW]\n',
                                  '    user: "65533:65533"\n    privileged: true\n'])
def test_a_host_network_service_that_could_be_root_is_refused(tmp_path, line):
    result = posture(tmp_path, '    user: "65533:65533"\n', line)
    assert result.returncode != 0 and "host network" in result.stderr


def test_a_service_that_sees_host_processes_does_not_share_a_uid_with_them(tmp_path):
    result = posture(tmp_path, '    user: "65533:65533"\n', '    user: "65534:65534"\n')
    assert result.returncode != 0 and "must not run as nobody" in result.stderr


def test_the_shipped_posture_passes(tmp_path):
    result = posture(tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("suffix", ["", "@sha256:" + "0" * 64])
def test_a_gpu_image_is_refused_with_or_without_a_digest(tmp_path, suffix):
    image = next(ln.split("image: ")[1] for ln in (ROOT / "stack/demo/compose.yaml").read_text().splitlines()
                 if "image: ghcr.io/smk762/argus-forge:" in ln)
    result = posture(tmp_path, f"image: {image}\n", f"image: {image}-train{suffix}\n")
    assert result.returncode != 0 and "GPU image variants" in result.stderr


@pytest.mark.parametrize(("svc", "line"), [
    ("lens", "ARGUS_LENS_READ_ONLY=1"),
    ("lens", "ARGUS_LENS_URL_FETCH=off"),
    ("lens", "ARGUS_LENS_ALLOWED_BACKENDS=${ARGUS_BACKEND}"),
    ("lens", "ARGUS_LENS_TRUSTED_HOSTS=${DOMAIN}"),
    ("curator", "ARGUS_CURATOR_TRUSTED_HOSTS=${DOMAIN}"),
    ("curator", "ARGUS_CURATOR_ALLOW_MOVE=0"),
    ("curator", "ARGUS_CURATOR_ALLOW_DELETE=0"),
    ("quarry", "ARGUS_QUARRY_HOME=${QUARRY_HOME}"),
    ("quarry", "ARGUS_QUARRY_ALLOW_FETCH=0"),
    ("proof", "ARGUS_PROOF_READ_ONLY=1"),
    ("proof", "ARGUS_PROOF_TRUSTED_HOSTS=${DOMAIN}"),
    ("atlas", "ARGUS_ATLAS_ALLOW_BAKE="),
    ("atlas", "ARGUS_ATLAS_ALLOW_OSM="),
    ("atlas", "ARGUS_ATLAS_TRUSTED_HOSTS=${DOMAIN}"),
])
def test_a_dropped_guard_fails(tmp_path, svc, line):
    result = posture(tmp_path, line, line.replace(line.split("=")[0].split()[-1], "UNRELATED"))
    assert result.returncode != 0 and f"{svc} must declare" in result.stderr


@pytest.mark.parametrize("line", [
    "CORTEX_PG_URL=x", "CORTEX_S3_ENDPOINT=x", "OTHER=${CORTEX_PG_URL}",
])
def test_a_store_credential_on_another_service_is_refused(tmp_path, line):
    known = "      - ARGUS_PROOF_READ_ONLY=1\n"
    result = posture(tmp_path, known, known + f"      - {line}\n")
    assert result.returncode != 0 and "only lens may hold a store credential" in result.stderr


@pytest.mark.parametrize("mount", [
    "/srv/argus/proof:/x", "/opt/argus/.env:/x", "/var/lib/argus:/x:rw", "./local:/x", "/srv/argus/proof:/x:z",
    "{type: bind, source: /etc, target: /x}",
])
def test_a_writable_host_path_is_refused_wherever_it_is(tmp_path, mount):
    known = "      - caddy_data:/data\n"
    result = posture(tmp_path, known, known + f"      - {mount}\n")
    assert result.returncode != 0 and "must be mounted read-only" in result.stderr


@pytest.mark.parametrize("mount", [
    "/etc/x:/x:ro", "/:/x:ro,rslave", "named:/x", "{type: bind, source: /etc, target: /x, read_only: true}",
])
def test_a_read_only_host_path_or_a_named_volume_passes(tmp_path, mount):
    known = "      - caddy_data:/data\n"
    result = posture(tmp_path, known, known + f"      - {mount}\n")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("env", "want"), [
    ({"QUARRY_HOME": "old"}, "old"),
    ({"QUARRY_HOME": "old", "ARGUS_QUARRY_HOME": "new"}, "new"),
    ({"QUARRY_HOME": "old", "ARGUS_QUARRY_HOME": "new", "SRC_QUARRY_HOME": "src"}, "src"),
    ({}, ""),
])
def test_the_tape_takes_the_quarry_pool_from_either_name(env, want):
    text = (ROOT / "scripts/build-tape.sh").read_text()
    line = next(ln for ln in text.splitlines() if ln.startswith("SRC_QUARRY_HOME="))
    result = subprocess.run(["bash", "-uc", line + '\nprintf %s "$SRC_QUARRY_HOME"'], capture_output=True, text=True,
                            timeout=60, env={"PATH": "/usr/bin:/bin", **env})
    assert (result.returncode, result.stdout) == (0, want)


@pytest.mark.parametrize("missing", ["terraform", "python3", "curl"])
def test_a_missing_tool_stops_the_checks(tmp_path, missing):
    # Without curl, every pullability check would end in a warning and the script in "all checks passed".
    for name in {"terraform", "python3", "curl"} - {missing}:
        (tmp_path / name).write_text("#!/bin/sh\n")
        (tmp_path / name).chmod(0o755)
    body = HELPERS + between("command -v terraform", "pip install pyyaml)\"\n") + "echo reached\n"
    result = subprocess.run([shutil.which("bash"), "-c", body], env={"PATH": str(tmp_path)},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0 and "reached" not in result.stdout
    assert f"missing dependency: {missing}" in result.stderr
