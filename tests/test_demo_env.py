"""The demo host's rendered .env holds a secret only when a service on that host reads it."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def sensitive_variables():
    variables = (ROOT / "modules/demo/variables.tf").read_text()
    blocks = re.findall(r'^variable "(\w+)" \{\n(.*?)^\}', variables, re.S | re.M)
    return {name for name, body in blocks if re.search(r"^\s*sensitive\s*=\s*true", body, re.M)}


def test_every_secret_on_the_demo_host_has_a_consumer():
    secret = sensitive_variables()
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    keys = {key for key, var in re.findall(r"^\s*([A-Z][A-Z0-9_]*)='?\$\{(\w+)\}", template, re.M) if var in secret}
    assert {"ARGUS_LENS_API_TOKEN", "TAPE_DUMP_URL"} <= keys, "the template is no longer read correctly"
    stack = "".join(p.read_text() for p in (ROOT / "stack/demo").iterdir() if p.is_file())
    assert sorted(k for k in keys if not re.search(rf"\$\{{?{k}\b", stack)) == []


def test_the_only_store_credential_on_the_demo_host_is_the_read_only_caption_role():
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    assert re.findall(r"^\s*(CORTEX_\w+=.*)$", template, re.M) == ["CORTEX_PG_URL=${lens_replay_pg_url}"]
    assert "lens_replay_pg_url = module.core.lens_replay_pg_url" in (ROOT / "main.tf").read_text()
    [dsn] = re.findall(r"postgresql://[^\"]+", (ROOT / "modules/core/outputs.tf").read_text())
    assert dsn.startswith("postgresql://lens_replay:${var.lens_replay_db_password}@")


def credentials(template, secret):
    """Keys set from a sensitive variable, named like a credential, or holding a URL with a login in it."""
    named = re.compile(r"PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|ACCESS_KEY|API_KEY|PRIVATE_KEY|DSN|DATA_SOURCE")
    return {key for key, value in re.findall(r"^\s*([A-Z][A-Z0-9_]*)=(.*)$", template, re.M)
            if named.search(key) or re.search(r"://[^/\s]*@", value)
            or secret & set(re.findall(r"\$\{(\w+)\}", value))}


def test_the_demo_host_holds_no_credential_beyond_these():
    # A new one, whatever its prefix, is a decision about a public host: add it here on purpose.
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    assert credentials(template, sensitive_variables()) == {
        "CORTEX_PG_URL", "TAPE_DUMP_URL", "ARGUS_LENS_API_TOKEN", "ARGUS_CURATOR_API_TOKEN", "ARGUS_FORGE_API_TOKEN"}


@pytest.mark.parametrize("line", ["PG_PASSWORD=x", "QDRANT_API_KEY=${plain}", "STORE=postgresql://u:p@h/db", "ANY=${hidden}"])
def test_a_credential_is_noticed_under_any_prefix(line):
    assert credentials(f"      {line}\n      DOMAIN=${{domain}}\n", {"hidden"}) == {line.split("=")[0]}


def test_curators_export_root_is_empty_and_not_configurable():
    # curator refuses /export while this is empty, so no input may fill it in on the public host.
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    assert re.findall(r"^\s*ARGUS_CURATOR_EXPORT_ROOT=(.*)$", template, re.M) == [""]


def test_lens_replays_and_calls_no_hosted_model():
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    assert re.findall(r"^\s*ARGUS_BACKEND=(.*)$", template, re.M) == ["replay"]
    assert "OPENAI_COMPAT" not in template + (ROOT / "stack/demo/compose.yaml").read_text()


def test_the_demo_host_is_not_given_the_url_of_cores_tape():
    # That URL reads every store, and this host is public.
    main = (ROOT / "main.tf").read_text()
    core, demo = (re.search(rf'^module "{m}" \{{\n(.*?)^\}}', main, re.S | re.M).group(1) for m in ("core", "demo"))
    urls = [re.findall(r"^\s*tape_dump_url\s*=\s*(\S+)", body, re.M) for body in (core, demo)]
    assert urls == [["var.tape_dump_url"], ["var.demo_tape_dump_url"]]
    assert not re.search(r"var\.tape_dump_url", demo)
