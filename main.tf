locals {
  # Fixed private addresses so cloud-init can template connection strings
  # without a second apply.
  core_private_ip = "10.0.1.10"
  demo_private_ip = "10.0.1.20"

  # The repo tarball each host's argus-update fetches its stack/<tier>/ from
  # (#18). Service definitions, pins, routes and restore scripts live there,
  # not in user_data -- so a pin bump is a merge plus an in-place update.
  # codeload takes a bare ref: a branch, a tag, or a commit SHA all work.
  stack_tarball_url = "https://codeload.github.com/${var.stack_repo}/tar.gz/${var.stack_ref}"
}

resource "hcloud_ssh_key" "admin" {
  name       = "${var.project}-admin"
  public_key = var.ssh_public_key
}

resource "hcloud_network" "argus" {
  name     = var.project
  ip_range = "10.0.0.0/16"
}

resource "hcloud_network_subnet" "argus" {
  network_id   = hcloud_network.argus.id
  type         = "cloud"
  network_zone = var.network_zone
  ip_range     = "10.0.1.0/24"
}

# Generated here, never committed, never printed. Both tiers read them from
# state via module outputs.
resource "random_password" "postgres" {
  length  = 32
  special = false
}

# The role the demo's lens replays captions through. Not the owner's password:
# the demo host is public, and this role can only read two tables (ADR 0013).
resource "random_password" "lens_replay_db" {
  length  = 40
  special = false
}

resource "random_password" "minio" {
  length  = 40
  special = false
}

# Grafana admin login. Default admin/admin is never acceptable on a box whose
# dashboard is reachable from the admin IP.
resource "random_password" "grafana" {
  length  = 24
  special = false
}

# Service tokens (cortex ADR-0012, ADR 0011 here). lens, curator and forge
# refuse every write without their own bearer token; Caddy holds all three and
# adds the right one to the writes it routes, so a write reaches a service only
# through the edge's refusals. Each service holds only its own.
resource "random_password" "service_token" {
  for_each = toset(["lens", "curator", "forge"])
  length   = 40
  special  = false
}

module "core" {
  source = "./modules/core"

  project     = var.project
  location    = var.location
  server_type = var.server_type
  image       = var.image
  ssh_key_ids = [hcloud_ssh_key.admin.id]
  network_id  = hcloud_network.argus.id
  private_ip  = local.core_private_ip
  admin_ip    = var.admin_ip

  postgres_password       = random_password.postgres.result
  lens_replay_db_password = random_password.lens_replay_db.result
  minio_secret_key        = random_password.minio.result
  tape_dump_url           = var.tape_dump_url
  stack_tarball_url       = local.stack_tarball_url

  # Monitoring: Prometheus/Grafana live here; Prometheus also scrapes the demo
  # tier's node_exporter over the private network.
  grafana_admin_password = random_password.grafana.result
  demo_private_ip        = local.demo_private_ip

  # The server's network block fails if the subnet isn't up yet. The preflight
  # gate (preflight.tf) already fails the whole plan before anything is created,
  # so naming it here is ordering clarity, not the gate itself.
  depends_on = [hcloud_network_subnet.argus, data.hcloud_location.target]
}

module "demo" {
  source = "./modules/demo"

  project     = var.project
  location    = var.location
  server_type = var.server_type
  image       = var.image
  ssh_key_ids = [hcloud_ssh_key.admin.id]
  network_id  = hcloud_network.argus.id
  private_ip  = local.demo_private_ip
  admin_ip    = var.admin_ip
  domain      = var.domain

  stack_tarball_url = local.stack_tarball_url

  # Seeds the quarry/forge/proof/samples mounts (#9). Its own archive and URL,
  # never core's: this host is public, and that URL reads every store.
  tape_dump_url = var.demo_tape_dump_url

  # lens replays the tape's captions from core (ADR 0013).
  lens_replay_pg_url = module.core.lens_replay_pg_url

  lens_api_token    = random_password.service_token["lens"].result
  curator_api_token = random_password.service_token["curator"].result
  forge_api_token   = random_password.service_token["forge"].result

  depends_on = [hcloud_network_subnet.argus, data.hcloud_location.target]
}
