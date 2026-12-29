#!/usr/bin/env bash
# Keep containers away from the cloud metadata service. Hetzner serves this
# host's user_data there, and user_data carries the host's secrets (docs/adr/0008),
# so without this any container, or a request forged through one, could read them.
#
# The first rule sits in raw PREROUTING: it sees only packets arriving on an
# interface, so containers on a bridge are blocked and the host's own cloud-init
# is not. A host-network container (node-exporter here) sends as the host does, so
# the second rule, in raw OUTPUT, lets only root ask: cloud-init is root, and
# check-cloud-init.sh refuses a host-network service that is. Docker never flushes
# those chains, and the unit runs before Docker does on every boot.
#
# Hetzner also answers on the link-local fe80::a9fe:a9fe, which cloud-init tries
# first. No router forwards that, so only the host's network needs the rule. It is
# TCP only: the kernel's own neighbour probes have no owner, and would match.
#
# The same file in both tiers: each host fetches only its own (tests/test_metadata_guard.py).
set -euo pipefail

cat > /etc/systemd/system/argus-metadata-guard.service <<'UNIT'
[Unit]
Description=Block containers from the cloud metadata service
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -w -t raw -C PREROUTING -d 169.254.169.254 -j DROP 2>/dev/null || iptables -w -t raw -I PREROUTING -d 169.254.169.254 -j DROP'
ExecStart=/bin/sh -c 'iptables -w -t raw -C OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j DROP 2>/dev/null || iptables -w -t raw -I OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j DROP'
ExecStart=/bin/sh -c 'ip6tables -w -t raw -C OUTPUT -d fe80::a9fe:a9fe -p tcp -m owner ! --uid-owner 0 -j DROP 2>/dev/null || ip6tables -w -t raw -I OUTPUT -d fe80::a9fe:a9fe -p tcp -m owner ! --uid-owner 0 -j DROP'

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable argus-metadata-guard.service
# restart, not start: a unit that already ran stays "active" and would not re-check the rule.
systemctl restart argus-metadata-guard.service
