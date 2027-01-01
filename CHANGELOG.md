# Changelog

All notable changes to argus-halo. Versions follow [Semantic Versioning](https://semver.org/); before 1.0 a minor
bump may break things.

## [Unreleased]

### Changed

- proof and atlas are told the demo's domain (`ARGUS_PROOF_TRUSTED_HOSTS`, `ARGUS_ATLAS_TRUSTED_HOSTS`), as lens, curator
  and forge already are. Their next releases refuse every request under an unlisted host name, and Caddy passes the
  public one on. The pinned versions already read both settings; `.env` is unchanged, so no host is replaced.
- **The demo runs forge 0.6.0** (was 0.5.0), a security release: `POST /config` and `/inspect` no longer follow a symlink
  out of the export root, and `POST /run` can't name the script it executes. The demo's forge stays read-only.
- **The demo host gets its own tape.** `make tape` now builds `demo-tape.tar.zst` beside `tape.tar.zst`, and the demo
  host is given a presigned URL for that one alone, so the public host no longer holds a URL that reads core's stores.
  **Upgrading:** run `make tape` and set the new `demo_tape_dump_url` workspace variable as well as `tape_dump_url`.
  Without it the demo host starts unseeded, and `plan` warns. Refreshing `tape_dump_url` no longer rebuilds the demo host.
- **lens replays the captions the tape recorded, and calls no hosted model** (#117, ADR 0013). An image with no recorded
  caption is a `404`, uploads included. It reads core's Postgres through a new role that can only read the
  `source_asset` and `caption` tables. **Upgrading:** delete the `lens_caption_api_key`, `lens_caption_base_url` and
  `lens_caption_model` workspace variables, and revoke the key if nothing else uses it. Both hosts' `user_data` changes, so the next apply
  **replaces both hosts**: refresh `tape_dump_url` first. `make tape` now names each sample image that has no caption.
- The demo host's `.env` no longer carries the reserved `CORTEX_*` keys, two of them store credentials nothing there
  reads. Rotating the Postgres or MinIO password now rebuilds core alone. The key set is part of `user_data`, so the next apply **replaces the demo
  host**.
- Pins: quarry 0.5.0 to 0.7.1, proof 0.9.0 to 0.11.0, curator 0.28.0 to 0.29.1, lens 0.20.0 to
  0.20.1, studio 0.7.1 to 0.8.0, atlas 0.7.0 to 0.7.1. Data recorded with the
  old versions still loads.
- quarry and proof now require a service token for writes, and the demo gives them none: quarry's archive fetch answers
  `503` behind the edge (it was `403`), and proof's writes stay `403` because it is read-only.
- lens, atlas, quarry and curator are configured through their `ARGUS_<SERVICE>_*` names alone, which the pinned images
  read. The `.env` keys are unchanged, so this does not replace the host. Rolling back lens before 0.20.0, atlas or
  quarry before 0.7.0, or curator before 0.29.0 needs the old names again.
- `build-tape.sh` takes the quarry pool from `ARGUS_QUARRY_HOME` too; `QUARRY_HOME` still works.
- `make tape` stops when `pg_dump` is newer than core's Postgres or a Qdrant collection name can't be restored, leaves
  out seed links that point outside their directory, and deletes its Qdrant snapshot after a failed download too.

### Fixed

- `make tape` no longer prints the presigned tape URLs. It writes them to `tape-urls.env` (`URLS_OUT`), mode 0600. It
  also keeps the source database's password off the `pg_dump` and `psql` command lines.
- `make tape` and core's restore no longer put storage keys on `mc`'s command line, and git ignores the tape archives.
- Containers on both hosts can no longer read `user_data`, which carries the host's secrets, from the metadata service.
  That includes node-exporter, which is on the host's network, core's restore, whose `mc` container no longer is, and
  the config check core's first boot runs before anything else.
- node-exporter no longer shares a user with postgres-exporter, whose environment holds the Postgres password.
- Core's compose file refuses to start when `PRIVATE_IP` is unset, instead of publishing the stores on every interface.
  It also refuses an empty Postgres, MinIO or Grafana password.
- The CSP report sink keeps no userinfo from a URL it can't parse, brackets IPv6 hosts, accepts a report whose line
  number is `Infinity`, and no longer lets filtered reports use up the sample slots of real ones.
- Core's `apply.sh` loads a changed Grafana provisioning file, and refuses a scrape config prometheus rejects before
  it replaces the live one.
- `check-cloud-init.sh` fails on a registry's 401 or 403 for a pinned image, reads `$VAR` as well as `${VAR}`, and
  finds a committed `.env` in any directory.
- `make tape` stops when it can't list the source bucket, instead of building a tape without blobs.
- A caller that reaches the demo's origin directly can no longer pick its own rate-limit key for the CSP report sink.
- The project page's CSP lets Cloudflare Web Analytics send its data.
- The demo forge lists `$DOMAIN` in `ARGUS_FORGE_TRUSTED_HOSTS`, so a same-origin
  `POST /config` from the studio frontend is not refused as cross-site.
- Finishing a core restore that stopped partway keeps the stores it had already filled, instead of loading them again
  over anything written since. Continuing with a different tape needs `TAPE_FORCE=1`.
- Both restore scripts keep the presigned tape URL out of curl's command line, and a restore run by hand waits for a
  running `argus-update`.

## [0.1.0] - 2026-12-21

The first tagged release. It lists what changed since `main` was last advanced (`7bd9bf0`, 2026-11-25).

### Breaking changes

These matter to anyone running the stack. The public stack is not running.

- **lens, curator and forge now need a service token for every write** (ADR 0011). Terraform generates the three
  tokens and Caddy adds each to its service's route. **Migrate:** `terraform apply` before `argus-update`. The new
  `.env` keys change `user_data`, so the apply **replaces the demo host** (a new IPv4 and a new Caddy
  certificate). A host that only runs `argus-update` gets the new services without their tokens.
- **`admin_ip` must be a /24 or narrower** (it was /8), or a /48 or narrower for IPv6. Narrow the HCP workspace variable before the next plan.
- **The edge rate limit is 3 requests per 10 seconds** per IP on caption, scan and upload (it was 15 per minute).
  That is about 18 per minute, slightly looser: Cloudflare's free plan allows only a 10-second period.
- **A forced re-seed (`SEED_FORCE=1`) now removes what the new tape lacks**, and is refused when the tape has no
  `demo/` subtree.
- **The restore stops when it can't read the running Qdrant version**, instead of skipping the version check.

### Added

- A CSP and Trusted Types report sink behind `POST /api/csp-reports/` (ADR 0012). It keeps per-day counts and
  nothing that identifies a visitor; read them on the host (runbook).
- `check_stock` variable: CI's plans warn when a server type is out of stock instead of failing.
- Project page: `robots.txt`, `sitemap.xml`, its own link preview card, IndexNow submission and a real 404.

### Changed

- The project page deploys through the suite's Pages workflow: a `v*` tag is production, and a `dev` commit that
  changes `web/` is staging.
- Pins: studio 0.6.0 to 0.7.1 (with its `ARGUS_*_BROWSER_URL` names), lens 0.15.0 to 0.19.1, curator 0.24.0 to
  0.27.0, proof 0.8.0 to 0.9.0, Grafana 13.3.1 to 13.4.0, and newer Terraform providers.
- Decisions are numbered records in `docs/adr/`.
- The cost estimate is about €12 a month plus VAT.

### Fixed

- The project page's CSP no longer blocks Cloudflare Web Analytics.
- A Caddyfile change reloads Caddy, and an apply with Caddy not running now fails.
- The restore no longer reports a present `demo/` subtree as absent, and loads the lineage dump in one transaction.
- A core update stops if a private address is unset, instead of writing an empty Prometheus target.

### Security

- The edge refuses `/admin` at any depth, the trailing-slash forms of refused routes, and atlas's `/osm`,
  `/controls` and `/tiles` sub-routes.
- The rate limit also matches the non-canonical lens and curator paths that Caddy still routes.
- node-exporter listens only on the private address.
- Restores keep the database password and the presigned tape URL off command lines.
- The CI plan job takes its token from the `terraform-plan` environment, which needs a required reviewer before the
  token is added (runbook §1).
