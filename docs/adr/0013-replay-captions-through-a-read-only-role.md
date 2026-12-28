---
status: proposed
date: 2026-12-28
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, lens, lineage, captions]
---

# 0013. Replay captions from core through a role that can only read them

## Context and problem

The demo replays recorded GPU work ([ADR-0002](0002-replay-recorded-gpu-work-no-gpu-host.md)), but its captions were
live calls to a hosted model with a metered key. lens has had a `replay` backend since 0.5.0, which returns the captions
in cortex's lineage store. That store is on core, and the public demo host has held no store credential since #114.

## Decision drivers

- A visitor should see the captions the pipeline recorded, and cost nothing.
- A compromise of the public host should not reach the stores
  ([ADR-0001](0001-split-the-demo-across-two-hosts.md)).

## Considered options

1. **Replay from core's Postgres, through a role of its own.** Chosen (#117).
2. **Stay on the hosted model.** Rejected: a metered key on a public host, and captions the tape did not record.
3. **Replay with the owner's login.** Rejected: whoever takes the demo host could rewrite or drop the lineage store.
4. **A second Postgres on the demo host, seeded from the tape.** Rejected: another service on a small host, and a second
   restore path, to avoid a login that can only read captions the demo shows anyway.

## Decision

- lens runs `ARGUS_LENS_BACKEND=replay` and may use no other backend. An image with no recording is a `404`.
- `stack/core/lens-replay-role.sql` makes the role `lens_replay`: `SELECT` on `source_asset` and `caption`, no other
  table, no temporary tables, five connections and a five-second statement limit. It has its own generated password.
- `apply.sh` applies the role on every run and `restore-tape.sh` after each restore, because the dump recreates the
  tables without their grants.
- On the demo host, lens alone gets the DSN. The `lens_caption_*` variables are removed.

## Consequences

- Good: no metered key, and no call off the two hosts to caption.
- Good: `make smoke` runs the real role script against Postgres, and tries to write and to read another table.
- Bad: someone who takes the demo host can read every recorded caption, asset path and hash in the lineage, not only the
  samples'. A tape should hold only what the demo may show.
- Bad: captions depend on core being up. An image a visitor uploads has no recording, so it gets a `404`.
- Bad: rotating this password replaces both hosts, because it is in both `.env` files.
- Neutral: the connection is not encrypted. It stays on the private network between the two hosts.

## Sources

- #117 (the decision); #15 and #114 (no store credential without a reader); smk762/argus-lens#45.
- argus-lens `docs/replay.md`, and its ADR-0005.
