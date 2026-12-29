#!/usr/bin/env bash
# Bring the core tier to the state this stack checkout describes. Run by
# /opt/argus/argus-update after every fetch (first boot included), so it must
# be idempotent: mkdirs are -p, the tape restore is marker-gated, and
# `compose up -d` only touches services whose definition changed.
set -euo pipefail
cd "$(dirname "$0")"

set -a
# shellcheck source=/dev/null
. /opt/argus/.env
# shellcheck source=/dev/null
. /opt/argus/deploy.env
set +a

# Before any container starts, the promtool one below included: they must not
# read this host's secrets from the metadata service.
./metadata-guard.sh

# Scrape targets carry host private IPs, which prometheus cannot read from its
# environment -- render them in here. $-substitution only for the two names
# listed, so a future ${...} in the template cannot be swallowed silently.
# envsubst renders an unset listed name as "" (set -u does not reach it), which
# would leave a `:9100` target and a reload prometheus rejects -- with only a
# warning below. Refuse before anything is written.
: "${PRIVATE_IP:?is unset or empty -- prometheus.yml would get an empty scrape target}"
: "${DEMO_PRIVATE_IP:?is unset or empty -- prometheus.yml would get an empty scrape target}"
tmp_prom="$(mktemp /opt/argus/prometheus.yml.XXXXXX)"
trap 'rm -f "$tmp_prom"' EXIT
envsubst '$PRIVATE_IP $DEMO_PRIVATE_IP' < prometheus.yml.tpl > "$tmp_prom"
[ -s "$tmp_prom" ] || { echo "rendered prometheus.yml is empty" >&2; exit 1; }
# Ask prometheus itself before the live file changes. A SIGHUP succeeds even when
# the config is then rejected: the old one stays loaded, nothing says so, and the
# bad file stops the container at its next start. 0644: promtool is not root.
# Mounted over the service's own path: `run` brings the service's volumes along,
# and on a first boot Docker would create the missing live file as a directory.
chmod 644 "$tmp_prom"
docker compose -p argus -f compose.yaml run --rm --no-deps -T \
  -v "$tmp_prom:/etc/prometheus/prometheus.yml:ro" --entrypoint promtool prometheus \
  check config /etc/prometheus/prometheus.yml </dev/null >&2 \
  || { echo "could not validate the rendered prometheus.yml; the live file is unchanged" >&2; exit 1; }
# Write through the existing file so the container's single-file bind mount
# keeps its inode and sees the update on SIGHUP without a recreate.
cat "$tmp_prom" > /opt/argus/prometheus.yml
rm -f "$tmp_prom"
trap - EXIT

mkdir -p /opt/argus/data/postgres /opt/argus/data/qdrant /opt/argus/data/minio

# The sourced env above also feeds compose's ${VAR} interpolation (PRIVATE_IP,
# GRAFANA_PORT); each service lists the keys it gets.
# -p pins the project name: compose derives it from the compose-file directory
# otherwise, and this file used to live in /opt/argus ("argus") but now lives
# in /opt/argus/stack -- an unpinned name would orphan every container and
# named volume (grafana_data!) on the first in-place update.
#
# Grafana goes first, so `up` creates it afresh. Its provisioning mount points at
# the directory argus-update has just swapped out, and `up` sees no change to act
# on, so an edit there would never load. Its data is in the grafana_data volume.
docker compose -p argus -f compose.yaml rm -sf grafana
docker compose -p argus -f compose.yaml up -d --remove-orphans

# prometheus.yml was re-rendered above through the same inode the container
# mounts, but prometheus only re-reads its config on SIGHUP (the lifecycle
# API is not enabled) -- signal it, or a merged scrape-config change silently
# waits for the next container recreate. Harmless on first boot: the
# container just started on the fresh render.
docker compose -p argus -f compose.yaml kill -s SIGHUP prometheus \
  || echo "warning: could not SIGHUP prometheus -- it keeps the previous scrape config until restarted" >&2

# Not tolerated, unlike the demo's restore-seed.sh: that one runs before
# `compose up` and would block it, this one runs after. Its failure (a stale
# tape URL, a Qdrant minor mismatch) leaves core with empty stores, so it fails
# argus-update loudly and retries on the next run; once restored, the marker
# makes it a no-op.
./restore-tape.sh

# After the restore, so the tables exist. Every run, so a host whose tape was
# restored before this role existed gets it too.
./lens-replay-role.sh
