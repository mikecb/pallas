#!/bin/bash
# Start a local PostgreSQL and create the development and test databases.
# Safe to run repeatedly. For Debian/Ubuntu machines where PostgreSQL is
# installed as a system service (run as root or with sudo).
set -euo pipefail

service postgresql start >/dev/null
until su postgres -c "pg_isready -q"; do sleep 1; done

q() { su postgres -c "psql -tAc \"$1\""; }

q "select 1 from pg_roles where rolname = 'pallas'" | grep -q 1 ||
  q "create role pallas login password 'pallas' createdb" >/dev/null
for db in pallas pallas_test; do
  q "select 1 from pg_database where datname = '$db'" | grep -q 1 ||
    su postgres -c "createdb -O pallas $db"
done

echo "export PALLAS_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas"
echo "export PALLAS_TEST_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas_test"
