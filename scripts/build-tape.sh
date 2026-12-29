#!/usr/bin/env bash
#
# Build "the tape": the recorded pipeline run, as two archives. tape.tar.zst holds
# the store dumps core restores on first boot; demo-tape.tar.zst holds the demo/
# subtree the demo host is seeded from. Run this locally, against the stores the
# real pipeline populated (docs/tape.md, step 1). Invoked via `make tape`.
#
# Two archives, not one, because each host gets a presigned URL for its own: the
# demo host is public, and a URL for the whole tape would hand whoever takes it
# over core's stores as well.
#
# Archive layout -- the contract this script SHARES with two restore sides:
# core's (stack/core/restore-tape.sh) reads the store dumps; the demo host's
# (stack/demo/restore-seed.sh) reads the demo/ subtree. Change the layout,
# change all three. MANIFEST is in both.
#
#     MANIFEST                      what's inside + counts, for eyeballing
#     lineage.sql                   pg_dump of the lineage DAG (schema + data)
#     qdrant/<collection>.snapshot  one Qdrant snapshot per collection
#     blobs/...                     a mirror of the S3/MinIO bucket's objects
#     demo/samples/...              curator live-mode corpus (argus-halo#14)
#     demo/quarry/...               quarry provenance pool (ARGUS_QUARRY_HOME)
#     demo/exports/...              curated export forge renders configs from
#     demo/proof/...                precomputed EvalReports proof replays (#9)
#     demo/atlas/...                finished atlas jobs (job.json, previews, PMTiles)
#     demo/dem/...                  DEMs and vectors atlas may name (GET /inputs)
#
# Collections are discovered from the live Qdrant, not hardcoded: cortex's
# canonical ones are image_embeddings / tagset_embeddings, but callers may use
# others (argus-cortex/store/vector.py), so whatever is there is what we capture.
#
# Source stores default to a local dev suite and honour the CORTEX_* env. A bare
# `source .env` does NOT survive `make` (only exported vars reach a recipe), so
# point ENV_FILE at your cortex .env instead -- this script loads it with `set -a`:
#
#     ENV_FILE           dotenv to load first, e.g. ENV_FILE=../cortex/.env
#
# Override any individual value:
#
#     SRC_PG_URL         postgresql://argus:argus@localhost:5432/argus
#                        (its password reaches pg_dump and psql as PGPASSWORD, not in their arguments)
#     SRC_QDRANT_URL     http://localhost:6333
#     SRC_S3_ENDPOINT    http://localhost:9000
#     SRC_S3_ACCESS_KEY  minioadmin
#     SRC_S3_SECRET_KEY  minioadmin
#     SRC_S3_BUCKET      argus-tape
#     OUT                ./tape.tar.zst
#     DEMO_OUT           demo-tape.tar.zst beside OUT
#
# Demo-tier seed trees (#9) are local directories, each optional -- point them at
# the pipeline's local stores to seed the gallery/forge/proof pages, or leave them
# unset and that tier renders empty (the pre-#9 behaviour; a core-only tape still
# builds). The demo host extracts these; core ignores them:
#
#     SRC_SAMPLES        curator live-mode corpus  -> demo/samples (argus-halo#14)
#     SRC_QUARRY_HOME    quarry provenance pool    -> demo/quarry  (or $ARGUS_QUARRY_HOME, or the old $QUARRY_HOME)
#     SRC_FORGE_EXPORTS  curated export + captions -> demo/exports
#     SRC_PROOF_DIR      precomputed EvalReports    -> demo/proof
#     SRC_ATLAS_JOBS     finished atlas jobs        -> demo/atlas
#     SRC_ATLAS_DEM      DEMs atlas may name        -> demo/dem
#
# A Qdrant snapshot only restores into the SAME minor version, so the build
# refuses to pack a tape the demo could not restore. The minor is read from the
# qdrant image pin in stack/core/compose.yaml, so there is nothing to keep in
# sync by hand. Override only to build against a pin that is not in this
# checkout; the restore side re-checks the version regardless, from MANIFEST:
#
#     TAPE_QDRANT_MINOR  minor the restore side runs (default: read from the pin)
#
# Upload to R2 is opt-in: set the R2_* block and both archives are copied to the
# bucket and a presigned URL for each is written to URLS_OUT (mode 0600), for the
# tape_dump_url and demo_tape_dump_url workspace variables. The URLs are bearer
# credentials, so they are never printed. Without the block, the build stops at
# the local archives and tells you the next step.
#
#     R2_ACCOUNT_ID          Cloudflare account id (or set R2_ENDPOINT directly)
#     R2_ACCESS_KEY_ID       R2 S3 API token
#     R2_SECRET_ACCESS_KEY   R2 S3 API token secret
#     R2_BUCKET              defaults to the terraform `tape_bucket` output (aborts if unreadable)
#     R2_URL_EXPIRY          presign lifetime, default 168h (7d, R2's max)
#     URLS_OUT               tape-urls.env beside OUT; delete it once the variables are set
#
# Deliberately dependency-light: pg_dump, curl, jq, tar+zstd on the host, and
# Docker for the MinIO client (the pgsty/mc image, so there's no `mc` to install).

set -euo pipefail

# Load a dotenv first if asked (e.g. cortex's .env). `make` passes only EXPORTED
# vars to a recipe, so a bare `source .env && make tape` never reaches us; `set -a`
# re-exports everything the file defines so CORTEX_*/SRC_* resolve as documented.
if [ -n "${ENV_FILE:-}" ]; then
  [ -f "$ENV_FILE" ] || { printf 'error: ENV_FILE not found: %s\n' "$ENV_FILE" >&2; exit 1; }
  set -a
  # shellcheck source=/dev/null
  . "$ENV_FILE"
  set +a
fi

# --- config ------------------------------------------------------------------
SRC_PG_URL="${SRC_PG_URL:-${CORTEX_PG_URL:-postgresql://argus:argus@localhost:5432/argus}}"
SRC_QDRANT_URL="${SRC_QDRANT_URL:-${CORTEX_QDRANT_URL:-http://localhost:6333}}"
SRC_S3_ENDPOINT="${SRC_S3_ENDPOINT:-${CORTEX_S3_ENDPOINT:-http://localhost:9000}}"
SRC_S3_ACCESS_KEY="${SRC_S3_ACCESS_KEY:-${CORTEX_S3_ACCESS_KEY:-minioadmin}}"
SRC_S3_SECRET_KEY="${SRC_S3_SECRET_KEY:-${CORTEX_S3_SECRET_KEY:-minioadmin}}"
SRC_S3_BUCKET="${SRC_S3_BUCKET:-${CORTEX_S3_BUCKET:-argus-tape}}"
OUT="${OUT:-tape.tar.zst}"
DEMO_OUT="${DEMO_OUT:-$(dirname "$OUT")/demo-tape.tar.zst}"
MC_IMAGE="${MC_IMAGE:-pgsty/mc:RELEASE.2026-11-12T00-00-00Z}"

# Demo-tier seed sources (#9). Each optional -- unset means that tier ships empty.
SRC_SAMPLES="${SRC_SAMPLES:-}"
SRC_QUARRY_HOME="${SRC_QUARRY_HOME:-${ARGUS_QUARRY_HOME:-${QUARRY_HOME:-}}}"
SRC_FORGE_EXPORTS="${SRC_FORGE_EXPORTS:-}"
SRC_PROOF_DIR="${SRC_PROOF_DIR:-}"

# Trim any trailing slash so URL joins are clean.
SRC_QDRANT_URL="${SRC_QDRANT_URL%/}"
SRC_S3_ENDPOINT="${SRC_S3_ENDPOINT%/}"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || die "missing dependency: $1"; }
need pg_dump; need psql; need curl; need jq; need tar; need zstd; need docker

# --- 0. qdrant compatibility gate --------------------------------------------
# A Qdrant snapshot restores only into the same minor version, and the restore
# side runs a pinned image -- so a dev box on a different minor produces an
# archive that packs, uploads and validates fine, then fails on core at first
# boot with nothing to point at. That is the one silent path in an otherwise
# fail-loud script, so it runs FIRST: before mktemp, before the pg_dump, before
# anything that costs time or touches the source stores.
#
# The minor is READ from the qdrant image pin rather than restated here, so the
# two cannot drift. The restore side independently re-checks the version it
# actually booted with against the MANIFEST this script writes, which is what
# catches a pin moved on only one side.
CORE_COMPOSE="$(dirname "$0")/../stack/core/compose.yaml"
if [ -z "${TAPE_QDRANT_MINOR:-}" ]; then
  TAPE_QDRANT_MINOR="$(sed -n \
    's#^[[:space:]]*image:[[:space:]]*qdrant/qdrant:v\([0-9][0-9]*\.[0-9][0-9]*\)\..*#\1#p' \
    "$CORE_COMPOSE" 2>/dev/null | head -1)"
  [ -n "$TAPE_QDRANT_MINOR" ] || die "could not read the qdrant pin from $CORE_COMPOSE --
       run this from a checkout, or set TAPE_QDRANT_MINOR to the minor core restores on."
fi

# Capture explicitly: a bare `x="$(curl ... | jq ...)"` is a simple command, so
# under `set -e` a connection failure kills the script here and the guidance
# below never prints -- the case it was written for is the case it would miss.
src_qdrant_version=""
if ! src_qdrant_version="$(curl -fsS "$SRC_QDRANT_URL/" | jq -r '.version // empty')"; then
  die "could not reach a Qdrant at $SRC_QDRANT_URL -- is it up, and is SRC_QDRANT_URL right?"
fi
[ -n "$src_qdrant_version" ] || die "no version in the response from $SRC_QDRANT_URL -- is it Qdrant?"
src_qdrant_minor="$(printf '%s' "$src_qdrant_version" | cut -d. -f1,2)"
if [ "$src_qdrant_minor" != "$TAPE_QDRANT_MINOR" ]; then
  die "source Qdrant is $src_qdrant_version (minor $src_qdrant_minor) but the demo restores on
       $TAPE_QDRANT_MINOR.x -- snapshots do not cross minor versions, so this tape would fail to
       restore. Match your local Qdrant to $TAPE_QDRANT_MINOR.x, or move the qdrant pin in
       stack/core/compose.yaml (which is where this minor is read from)."
fi
say "source qdrant $src_qdrant_version matches the restore pin ($TAPE_QDRANT_MINOR.x)"

# --- 0b. postgres compatibility gate -----------------------------------------
# A dump sets parameters by the version of pg_dump that wrote it, and an older
# server refuses the ones it does not know (17 writes transaction_timeout, 16
# aborts on it). Core loads the dump with ON_ERROR_STOP, so that fails there, at
# first boot. Same reasoning as above: read the pin, and stop before any work.
core_pg_major="$(sed -n 's#^[[:space:]]*image:[[:space:]]*postgres:\([0-9][0-9]*\).*#\1#p' \
  "$CORE_COMPOSE" 2>/dev/null | head -1)"
[ -n "$core_pg_major" ] || die "could not read the postgres pin from $CORE_COMPOSE -- run this from a checkout."
pg_dump_major="$(pg_dump --version | sed -n 's/^pg_dump (PostgreSQL) \([0-9][0-9]*\).*/\1/p')"
[ -n "$pg_dump_major" ] || die "could not read a version from \`pg_dump --version\`"
if [ "$pg_dump_major" -gt "$core_pg_major" ]; then
  die "pg_dump is version $pg_dump_major but core restores on Postgres $core_pg_major, which may refuse its dump.
       Put a pg_dump $core_pg_major on PATH, or move the postgres pin in stack/core/compose.yaml."
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/qdrant" "$work/blobs"

# --- 1. lineage (Postgres) ---------------------------------------------------
# Plain SQL, no ownership/ACLs -- restore replays it into a fresh `argus` db that
# has no matching roles. This captures the WHOLE database named in SRC_PG_URL --
# that DB is the dedicated lineage store (POSTGRES_DB=argus) -- so point SRC_PG_URL
# at the pipeline's argus DB and nothing unrelated rides along.
# `--clean --if-exists` makes the dump DROP each object
# before recreating it, so a re-seed (or a retry after a partially-failed
# restore) replays cleanly instead of erroring on existing tables / doubling
# rows. Restore runs it under `psql -v ON_ERROR_STOP=1`, so a genuine failure
# aborts loudly rather than being silently recorded as a successful seed.
# Any local user can read a command line, so the password leaves the URL here and
# travels in the environment, which libpq reads. A password spelled any other way
# is refused rather than passed on.
if [[ "$SRC_PG_URL" =~ (^|[?\&[:space:]])password[[:space:]]*= ]]; then
  die "SRC_PG_URL carries a password= parameter, which would show on pg_dump's command line.
       Write it as postgresql://user:password@host/db, or set PGPASSWORD instead."
fi
if [[ "$SRC_PG_URL" =~ ^(postgres(ql)?://[^/@:]*):([^/@]*)@(.*)$ ]]; then
  SRC_PG_URL="${BASH_REMATCH[1]}@${BASH_REMATCH[4]}"
  pg_password="${BASH_REMATCH[3]//\\/\\\\}"
  if [ -n "$pg_password" ]; then
    # %XX is the URL's escape; printf's is \xXX.
    printf -v PGPASSWORD '%b' "${pg_password//%/\\x}"
    export PGPASSWORD
  fi
fi
# An unescaped / or @ ends the password early, and libpq reads the rest as the
# host. Refuse it here, or the rest shows in the line below and in pg_dump's arguments.
if [[ "$SRC_PG_URL" =~ ^postgres(ql)?://[^/?@]*(@.*|[/?].*)@ ]]; then
  die "SRC_PG_URL has an @ where none belongs, so its password can't be told from its host.
       Percent-encode the password (/ is %2F, @ is %40), and any @ after the host."
fi
# Redact any user:pass@ before echoing the URL so a real password never hits the log.
say "pg_dump lineage  <-  $(printf '%s' "$SRC_PG_URL" | sed -E 's#://[^@/]+@#://***@#')"
pg_dump "$SRC_PG_URL" --no-owner --no-privileges --clean --if-exists --file "$work/lineage.sql"
# Count actual data rows, not statements: pg_dump emits a COPY block (rows
# between "COPY ... FROM stdin;" and the "\." terminator), plus any INSERTs.
pg_rows="$(awk '
  /^COPY .* FROM stdin;/ {c=1; next}
  c && /^\\\.$/          {c=0; next}
  c                      {n++}
  /^INSERT INTO /        {n++}
  END                    {print n+0}
' "$work/lineage.sql")"

# --- 2. vectors (Qdrant) -----------------------------------------------------
# For each collection: ask Qdrant to snapshot it, download the snapshot, then
# delete the server-side copy so repeated builds don't pile them up on the source.
say "qdrant snapshots  <-  $SRC_QDRANT_URL"

collections="$(curl -fsS "$SRC_QDRANT_URL/collections" | jq -r '.result.collections[].name')"
if [ -z "$collections" ]; then
  warn "no Qdrant collections found -- tape will carry no vectors"
fi
qdrant_count=0
# Iterate names line-by-line: a collection name with a space or glob metachar
# must not be word-split or globbed into a bad request (`for c in $collections`).
while IFS= read -r c; do
  [ -n "$c" ] || continue
  # The name goes into URLs here and into a file name that core's restore turns
  # back into a URL, so refuse one that would mean something else in either.
  case "$c" in
    *[!A-Za-z0-9._-]*) die "Qdrant collection '$c' has a character the tape cannot carry; use letters, digits, '.', '_' and '-'" ;;
  esac
  snap="$(curl -fsS -X POST "$SRC_QDRANT_URL/collections/$c/snapshots" | jq -r '.result.name')"
  [ -n "$snap" ] && [ "$snap" != "null" ] || die "Qdrant returned no snapshot name for '$c'"
  # Delete the server-side copy whether or not the download worked.
  got=0
  curl -fsS "$SRC_QDRANT_URL/collections/$c/snapshots/$snap" -o "$work/qdrant/$c.snapshot" || got=$?
  curl -fsS -X DELETE "$SRC_QDRANT_URL/collections/$c/snapshots/$snap" >/dev/null \
    || warn "could not delete snapshot $snap of '$c' on $SRC_QDRANT_URL"
  [ "$got" -eq 0 ] || die "could not download the snapshot of '$c' (curl exit $got)"
  say "  captured $c"
  qdrant_count=$((qdrant_count + 1))
done <<< "$collections"

# --- 3. blobs (MinIO / S3) ---------------------------------------------------
# `mc mirror` the whole bucket into blobs/. Run mc from its own image so the host
# needs no client; --network host lets it reach a localhost endpoint. Run as the
# invoking user (with a writable config dir) so the mirrored files -- and thus the
# temp dir -- are owned by us and cleanable, not left root-owned by the container.
say "mirror blobs  <-  $SRC_S3_ENDPOINT/$SRC_S3_BUCKET"
export SRC_S3_ENDPOINT SRC_S3_ACCESS_KEY SRC_S3_SECRET_KEY SRC_S3_BUCKET
docker run --rm --network host --user "$(id -u):$(id -g)" -e MC_CONFIG_DIR=/tmp/.mc \
  -e SRC_S3_ENDPOINT -e SRC_S3_ACCESS_KEY -e SRC_S3_SECRET_KEY -e SRC_S3_BUCKET \
  -v "$work/blobs:/blobs" --entrypoint sh "$MC_IMAGE" -ec '
    [ -n "${SRC_S3_BUCKET:-}" ] || { echo "SRC_S3_BUCKET is empty -- refusing to mirror all buckets" >&2; exit 1; }
    # The keys go in on stdin: the argv of mc is readable in /proc.
    printf "%s\n" "$SRC_S3_ACCESS_KEY" "$SRC_S3_SECRET_KEY" | mc alias set src "$SRC_S3_ENDPOINT" >/dev/null
    # Ask for the bucket itself, not the list of buckets, which credentials scoped
    # to one bucket may not read. Only a bucket that does not exist means "no
    # blobs". Any other failure (access denied, a dropped connection, a key that
    # "does not exist in our records") aborts, rather than pack an empty tape.
    if err="$(mc ls "src/$SRC_S3_BUCKET" 2>&1 >/dev/null)"; then
      mc mirror --overwrite "src/$SRC_S3_BUCKET" /blobs
    else
      case "$err" in
        *[Bb]"ucket"*"does not exist"*)
          # mc says this of any server that answers 404, such as another service on
          # that port. Listing the buckets tells: S3 lists them or denies access.
          if ! err="$(mc ls src 2>&1 >/dev/null)"; then
            case "$err" in
              *"Access Denied"*) ;;
              *) echo "$SRC_S3_ENDPOINT does not answer as an S3 endpoint: $err" >&2; exit 1 ;;
            esac
          fi
          echo "bucket $SRC_S3_BUCKET not found on source -- tape will carry no blobs" >&2 ;;
        *)
          echo "cannot list bucket $SRC_S3_BUCKET on source: $err" >&2
          exit 1 ;;
      esac
    fi
  '
blob_count="$(find "$work/blobs" -type f | wc -l | tr -d ' ')"

# --- 3b. demo-tier seed trees (#9) -------------------------------------------
# quarry/forge/proof and curator's live mode read from the demo host's local
# /srv/argus/* dirs, not from core's stores -- so their seed rides in a demo/
# subtree that the demo host's restore-seed.sh extracts (core ignores it). Each
# source is optional: unset yields an empty subtree and a warning, so a core-only
# tape (the pre-#9 shape) still builds and restores. The subtree names ARE the
# contract with restore-seed.sh -- samples/quarry/exports/proof/atlas/dem.
say "demo-tier seed  <-  local dirs (#9)"
mkdir -p "$work/demo"
demo_files=0
capture_tree() {  # capture_tree <label> <src dir> <dest subdir under demo/>
  local label="$1" src="$2" dest="$work/demo/$3"
  if [ -z "$src" ]; then
    warn "no $label seed source set -- the demo $label tier will render empty (#9)"
    return 0
  fi
  [ -d "$src" ] || die "$label seed source is not a directory: $src"
  mkdir -p "$dest"
  # Copy the contents, not the dir itself, so the subtree root is <dest> and the
  # restore side drops it straight onto /srv/argus/<tier> without a nested level.
  cp -a "$src/." "$dest/"
  # A link that leads out of the tree names a path on this machine: broken on the
  # demo host, or pointing at one of its own files. Links inside the tree stay;
  # one that spells its target as an absolute path in the source is made relative,
  # so it leads to the copy.
  local link target root; root="$(realpath -- "$src")"
  while IFS= read -r -d '' link; do
    target="$(readlink -- "$link")"
    if [ "${target#/}" != "$target" ]; then
      target="$(realpath -m -- "$target")"
      case "$target" in
        "$root"/*) ln -sfnr -- "$dest/${target#"$root"/}" "$link" ;;
      esac
    fi
    case "$(realpath -m -- "$link" 2>/dev/null)" in
      "$(realpath -- "$dest")"/*) ;;
      *) warn "$label: left out ${link#"$dest"/}, a link to $(readlink -- "$link")"; rm -f -- "$link" ;;
    esac
  done < <(find "$dest" -type l -print0)
  local n; n="$(find "$dest" -type f | wc -l | tr -d ' ')"
  demo_files=$((demo_files + n))
  say "  captured $label ($n files)  <-  $src"
}
capture_tree samples "$SRC_SAMPLES"       samples
capture_tree quarry  "$SRC_QUARRY_HOME"   quarry
capture_tree forge   "$SRC_FORGE_EXPORTS" exports
capture_tree proof   "$SRC_PROOF_DIR"     proof
capture_tree atlas   "${SRC_ATLAS_JOBS:-}" atlas
capture_tree dem     "${SRC_ATLAS_DEM:-}"  dem

# quarry's store is WAL-mode SQLite and the demo mounts its pool :ro -- quarry
# 0.2.3+ refuses to serve a DB with a non-empty -wal sidecar from a read-only
# mount (it cannot create the -shm there, and immutable mode would read a stale
# snapshot; argus-quarry#5). A tape captured while the source store had an open
# or uncleanly-closed connection carries exactly that, and it restores fine on
# a rw mount but 503s every quarry route on the demo host. So checkpoint OUR
# COPY into a self-contained DB before packing; the source store is untouched.
while IFS= read -r -d '' wal; do
  db="${wal%-wal}"
  # An orphan sidecar with no base DB is leftover garbage -- drop it.
  [ -f "$db" ] || { rm -f "$wal"; continue; }
  command -v sqlite3 >/dev/null 2>&1 \
    || die "the captured quarry pool has an un-checkpointed WAL ($(basename "$wal")), which
       quarry cannot serve from its read-only mount. Install sqlite3 so the build can
       checkpoint the copy, or checkpoint/stop the source store and re-run."
  sqlite3 "$db" 'PRAGMA wal_checkpoint(TRUNCATE);' >/dev/null
  rm -f "$wal" "$db-shm"
  say "  checkpointed $(basename "$db") -- quarry serves it from a :ro mount"
done < <(find "$work/demo" -path "$work/demo/quarry/*" -name '*-wal' -type f -print0 2>/dev/null)

# lens replays captions by the image's sha256 and 404s one with no recording
# (docs/adr/0013), so name every sample that would.
samples_total=0; samples_uncaptioned=0
if [ -d "$work/demo/samples" ]; then
  psql "$SRC_PG_URL" -v ON_ERROR_STOP=1 -qAt \
    -c 'SELECT DISTINCT a.sha256 FROM source_asset a JOIN caption c ON c.asset_id = a.id WHERE a.sha256 IS NOT NULL' \
    > "$work/captioned" || die "could not read the recorded captions from the source database"
  while IFS= read -r -d '' img; do
    samples_total=$((samples_total + 1))
    if ! grep -qxF "$(sha256sum < "$img" | cut -d' ' -f1)" "$work/captioned"; then
      samples_uncaptioned=$((samples_uncaptioned + 1))
      warn "no recorded caption for ${img#"$work/demo/"} -- lens will 404 it"
    fi
  done < <(find "$work/demo/samples" -type f \
    \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' -o -iname '*.webp' \) -print0)
  rm -f "$work/captioned"
  say "captions recorded for $((samples_total - samples_uncaptioned)) of $samples_total sample images"
fi

# --- 4. manifest + archive ---------------------------------------------------
{
  echo "# argus tape -- restored into core on first boot (docs/tape.md)"
  echo "lineage_rows=$pg_rows"
  echo "qdrant_collections=$qdrant_count"
  # Recorded because it is a restore PRECONDITION, not trivia: these snapshots
  # only load into a matching minor.
  echo "qdrant_version=$src_qdrant_version"
  echo "blobs=$blob_count"
  echo "source_bucket=$SRC_S3_BUCKET"
  echo "demo_seed_files=$demo_files"
  echo "samples_uncaptioned=$samples_uncaptioned"
} > "$work/MANIFEST"

say "packing $OUT and $DEMO_OUT"
# Normalize what the archive RECORDS: both restore sides extract as root, and
# root's tar restores recorded owners and modes verbatim -- so without this the
# tape carries the build box's uids and any restrictive local modes (0600
# SQLite files) straight onto the demo tiers, which non-root images read
# through :ro mounts (quarry 0.2.3+ is uid 10001). --mode is symbolic-chmod
# style, so X keeps directories traversable and preserves existing exec bits
# without adding any. restore-seed.sh still chmods per tier as a backstop for
# tapes built before this line.
pack() {  # pack <archive> <member...>
  local out="$1"; shift
  tar --zstd --owner=0 --group=0 --mode='u=rwX,go=rX' -cf "$out" -C "$work" "$@"
}
pack "$OUT" MANIFEST lineage.sql qdrant blobs
pack "$DEMO_OUT" MANIFEST demo
say "built $OUT ($(du -h "$OUT" | cut -f1)) -- ${pg_rows} lineage rows, ${qdrant_count} collections, ${blob_count} blobs"
say "built $DEMO_OUT ($(du -h "$DEMO_OUT" | cut -f1)) -- ${demo_files} demo-seed files"

# --- 5. upload to R2 (opt-in) ------------------------------------------------
R2_ENDPOINT="${R2_ENDPOINT:-}"
if [ -z "$R2_ENDPOINT" ] && [ -n "${R2_ACCOUNT_ID:-}" ]; then
  R2_ENDPOINT="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
fi

if [ -z "$R2_ENDPOINT" ] || [ -z "${R2_ACCESS_KEY_ID:-}" ] || [ -z "${R2_SECRET_ACCESS_KEY:-}" ]; then
  cat <<EOF

The local archives are ready but were NOT uploaded (no R2 credentials in env).
To publish them and get a tape_dump_url and a demo_tape_dump_url, either upload
both manually to the bucket from \`terraform output -raw tape_bucket\`, or re-run
with the R2_* block set:

  R2_ACCOUNT_ID=... R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=... make tape
EOF
  exit 0
fi

# Default the R2 destination to the bucket Terraform provisioned -- what
# `terraform output -raw tape_bucket` reports and the runbook tells you to use.
#
# If that lookup fails, ABORT rather than falling back to SRC_S3_BUCKET. The two
# names differ by default (`argus-halo-tape` vs `argus-tape`) and `mc mb
# --ignore-existing` below would happily create the wrong one -- publishing the
# tape into a bucket Terraform does not manage and `prevent_destroy` does not
# cover, which is exactly the durability claim dns.tf makes. A silent near-miss
# here looks like success right up until the bucket is deleted by someone tidying
# up. Name it explicitly with R2_BUCKET if you really do want somewhere else.
if [ -z "${R2_BUCKET:-}" ]; then
  R2_BUCKET="$(terraform output -raw tape_bucket 2>/dev/null || true)"
  [ -n "$R2_BUCKET" ] || die "could not read 'terraform output -raw tape_bucket' -- run this from
       an initialized checkout (terraform login && terraform init), or set R2_BUCKET explicitly.
       Refusing to guess: uploading to the wrong bucket looks like success."
fi
R2_URL_EXPIRY="${R2_URL_EXPIRY:-168h}"
say "upload  ->  $R2_ENDPOINT/$R2_BUCKET/{tape,demo-tape}.tar.zst"
abspath() { printf '%s/%s' "$(cd "$(dirname "$1")" && pwd)" "$(basename "$1")"; }
export R2_ENDPOINT R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY R2_BUCKET R2_URL_EXPIRY
# The container writes the URLs, and nothing else, to stdout. Remove an old file
# first: umask does not narrow the mode of one that exists.
URLS_OUT="${URLS_OUT:-$(dirname "$OUT")/tape-urls.env}"
rm -f "$URLS_OUT"
(umask 077 && : > "$URLS_OUT")
docker run --rm \
  -e R2_ENDPOINT -e R2_ACCESS_KEY_ID -e R2_SECRET_ACCESS_KEY -e R2_BUCKET -e R2_URL_EXPIRY \
  -v "$(abspath "$OUT"):/tape.tar.zst:ro" -v "$(abspath "$DEMO_OUT"):/demo-tape.tar.zst:ro" \
  --entrypoint sh "$MC_IMAGE" -ec '
    [ -n "${R2_BUCKET:-}" ] || { echo "R2_BUCKET is empty -- refusing to upload without a bucket" >&2; exit 1; }
    printf "%s\n" "$R2_ACCESS_KEY_ID" "$R2_SECRET_ACCESS_KEY" | mc alias set r2 "$R2_ENDPOINT" >/dev/null
    mc mb --ignore-existing "r2/$R2_BUCKET" >/dev/null
    publish() {  # publish <archive> <workspace variable>
      mc cp "/$1" "r2/$R2_BUCKET/$1" >&2
      # Capture then require a non-empty URL: set -e aborts if mc share fails, and
      # the emptiness check catches a parse miss (an mc output-format change) so a
      # broken publish fails loudly instead of writing nothing and exiting 0. The
      # output itself is not shown: it may hold the URL in the new format.
      raw="$(mc share download --expire="$R2_URL_EXPIRY" "r2/$R2_BUCKET/$1")"
      # Shell only: the mc image has no sed, grep or awk.
      url="$(printf "%s\n" "$raw" | while IFS= read -r line; do
        case "$line" in "Share: "*) printf "%s\n" "${line#Share: }" ;; esac
      done)"
      if [ -z "$url" ]; then
        echo "could not find the presigned URL for $1 in the output of mc share download" >&2
        exit 1
      fi
      printf "%s=%s\n" "$2" "$url"
    }
    publish tape.tar.zst tape_dump_url
    publish demo-tape.tar.zst demo_tape_dump_url
  ' > "$URLS_OUT" || { rm -f "$URLS_OUT"; die "the upload to R2 failed; no URLs were written"; }
say "uploaded -- the presigned URLs are in $URLS_OUT (readable by you alone, valid for $R2_URL_EXPIRY)"
say "set its two values as the tape_dump_url and demo_tape_dump_url workspace variables, marked sensitive, then delete it"
