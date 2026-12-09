#!/usr/bin/env bash

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCHEMA_FILE="${REPO_DIR}/sql/schema_postgres.sql"

if [[ -z "${DATABASE_URL:-}" ]]; then
  echo "DATABASE_URL is required. Export it before running this script." >&2
  exit 2
fi

if ! command -v psql >/dev/null 2>&1; then
  echo "psql is not installed. Install PostgreSQL client tools first." >&2
  exit 2
fi

if [[ ! -f "${SCHEMA_FILE}" ]]; then
  echo "Schema file not found: ${SCHEMA_FILE}" >&2
  exit 1
fi

echo "Applying Postgres schema to Supabase..."
psql "${DATABASE_URL}" -v ON_ERROR_STOP=1 -f "${SCHEMA_FILE}"

if [[ -x "${REPO_DIR}/.venv/bin/python" ]]; then
  PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

cd "${REPO_DIR}"

echo "Seeding defaults for stars profile..."
"${PYTHON_BIN}" -m app.main init-db

if [[ -f "${REPO_DIR}/.env.news" ]]; then
  echo "Seeding defaults for news profile (.env.news)..."
  "${PYTHON_BIN}" -m app.main --env-file .env.news init-db
fi

echo "Supabase bootstrap completed."
