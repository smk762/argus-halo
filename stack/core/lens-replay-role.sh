#!/usr/bin/env bash
# Create or refresh the read-only role the demo's lens replays captions through
# (docs/adr/0013). apply.sh runs it every time, and restore-tape.sh runs it after
# loading the lineage dump, which recreates the tables without their grants.
set -euo pipefail
set -a
# shellcheck source=/dev/null
. /opt/argus/.env
# shellcheck source=/dev/null
. /opt/argus/deploy.env
set +a
: "${LENS_REPLAY_DB_PASSWORD:?is unset or empty -- lens could not log in to replay captions}"

i=0
until pg_isready -h "$PRIVATE_IP" -U argus -q; do
  i=$((i + 1))
  [ "$i" -ge 150 ] && { echo "timed out waiting for postgres to become ready" >&2; exit 1; }
  sleep 2
done

# The new password goes in on stdin: psql's argv is readable in /proc. It is
# letters and digits only (random_password with special = false), so it can't
# break out of the quotes.
{ printf "\\\\set lens_password '%s'\n" "$LENS_REPLAY_DB_PASSWORD"; cat /opt/argus/stack/lens-replay-role.sql; } \
  | PGPASSWORD="$POSTGRES_PASSWORD" psql -h "$PRIVATE_IP" -p 5432 -U argus -d argus -q -v ON_ERROR_STOP=1 --single-transaction -f -
