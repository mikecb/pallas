#!/bin/bash
# Start a local PostgreSQL and create the development and test databases.
# Safe to run repeatedly. For Debian/Ubuntu machines where PostgreSQL is
# installed as a system service (run as root or with sudo). Needs the
# pgvector package: apt-get install postgresql-16-pgvector
set -euo pipefail

service postgresql start >/dev/null
until su postgres -c "pg_isready -q"; do sleep 1; done

q() { su postgres -c "psql -tAc \"$1\""; }

q "select 1 from pg_roles where rolname = 'pallas'" | grep -q 1 ||
  q "create role pallas login password 'pallas' createdb" >/dev/null
for db in pallas pallas_test pallas_eval; do
  q "select 1 from pg_database where datname = '$db'" | grep -q 1 ||
    su postgres -c "createdb -O pallas $db"
  # pgvector can only be installed by a superuser. It goes in its own schema,
  # which the tests leave alone when they empty the database.
  su postgres -c "PGOPTIONS=--client-min-messages=warning psql -q -d $db -c 'create schema if not exists ext' \
    -c 'create extension if not exists vector schema ext' \
    -c 'alter extension vector set schema ext' \
    -c 'grant usage on schema ext to pallas'" >/dev/null
done

echo "export PALLAS_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas"
echo "export PALLAS_TEST_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas_test"
