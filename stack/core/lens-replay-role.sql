-- The database role the demo's lens replays captions through (docs/adr/0013).
-- It reads the two tables the replay looks a caption up in, and nothing else.
-- Safe to run again: the tape's dump drops and recreates the tables, which drops
-- their grants. The caller sets lens_password.
SELECT 'CREATE ROLE lens_replay'
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lens_replay') \gexec
ALTER ROLE lens_replay WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT
  CONNECTION LIMIT 5 PASSWORD :'lens_password';
ALTER ROLE lens_replay SET default_transaction_read_only = on;
ALTER ROLE lens_replay SET statement_timeout = '5s';
-- PUBLIC can make temporary tables in any database by default; every role here inherits that.
REVOKE TEMPORARY ON DATABASE argus FROM PUBLIC;
-- No tape yet: the tables don't exist, and there is nothing to grant.
SELECT format('GRANT SELECT ON public.%I TO lens_replay', t)
  FROM unnest(ARRAY['source_asset', 'caption']) AS t
  WHERE to_regclass('public.' || t) IS NOT NULL \gexec
