#!/bin/bash
# Create the limited role that n8n connects as. Runs once, on first start.
# The password comes from WEM_N8N_PASSWORD in n8n/.env.
set -euo pipefail

psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v pw="$WEM_N8N_PASSWORD" -v db="$POSTGRES_DB" <<'EOSQL'
CREATE ROLE wem_n8n LOGIN PASSWORD :'pw';
GRANT CONNECT ON DATABASE :"db" TO wem_n8n;
GRANT USAGE ON SCHEMA raw, wem TO wem_n8n;

-- read the data and the report views
GRANT SELECT ON ALL TABLES IN SCHEMA raw TO wem_n8n;
GRANT SELECT ON ALL TABLES IN SCHEMA wem TO wem_n8n;

-- settings: read, and move the replay date on
GRANT UPDATE ON wem.settings TO wem_n8n;

-- run log: insert only (old rows go through wem.purge_run_log())
GRANT INSERT ON wem.run_log TO wem_n8n;
GRANT USAGE ON SEQUENCE wem.run_log_id_seq TO wem_n8n;

-- functions: only wem_n8n (and the owner) may call them
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA wem FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA wem TO wem_n8n;
EOSQL
