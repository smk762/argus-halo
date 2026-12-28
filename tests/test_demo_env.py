"""The demo host's rendered .env holds a secret only when a service on that host reads it."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_secret_on_the_demo_host_has_a_consumer():
    variables = (ROOT / "modules/demo/variables.tf").read_text()
    blocks = re.findall(r'^variable "(\w+)" \{\n(.*?)^\}', variables, re.S | re.M)
    secret = {name for name, body in blocks if re.search(r"^\s*sensitive\s*=\s*true", body, re.M)}
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    keys = {key for key, var in re.findall(r"^\s*([A-Z][A-Z0-9_]*)='?\$\{(\w+)\}", template, re.M) if var in secret}
    assert {"ARGUS_LENS_API_TOKEN", "TAPE_DUMP_URL"} <= keys, "the template is no longer read correctly"
    stack = "".join(p.read_text() for p in (ROOT / "stack/demo").iterdir() if p.is_file())
    assert sorted(k for k in keys if f"${{{k}" not in stack and f"${k}" not in stack) == []


def test_the_only_store_credential_on_the_demo_host_is_the_read_only_caption_role():
    template = (ROOT / "modules/demo/cloud-init.yaml.tftpl").read_text()
    assert re.findall(r"^\s*(CORTEX_\w+=.*)$", template, re.M) == ["CORTEX_PG_URL=${lens_replay_pg_url}"]
    assert "lens_replay_pg_url = module.core.lens_replay_pg_url" in (ROOT / "main.tf").read_text()
    [dsn] = re.findall(r"postgresql://[^\"]+", (ROOT / "modules/core/outputs.tf").read_text())
    assert dsn.startswith("postgresql://lens_replay:${var.lens_replay_db_password}@")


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
