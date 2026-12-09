#!/usr/bin/env bash

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <profile: stars|news> [env-file]" >&2
  exit 2
fi

PROFILE="$1"
ENV_FILE="${2:-}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="${REPO_DIR}/logs"
LOCKS_DIR="${REPO_DIR}/data/locks"

mkdir -p "${LOG_DIR}" "${LOCKS_DIR}"

LOCK_DIR="${LOCKS_DIR}/cron.${PROFILE}.lock"
if ! mkdir "${LOCK_DIR}" 2>/dev/null; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') profile=${PROFILE} skip=locked" >> "${LOG_DIR}/cron-${PROFILE}.log"
  exit 0
fi
trap 'rmdir "${LOCK_DIR}" 2>/dev/null || true' EXIT

if [[ -x "${REPO_DIR}/.venv/bin/python" ]]; then
  PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

{
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] start profile=${PROFILE}"
  if [[ -n "${ENV_FILE}" ]]; then
    "${PYTHON_BIN}" -m app.main --env-file "${ENV_FILE}" scan-once
  else
    "${PYTHON_BIN}" -m app.main scan-once
  fi
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] done profile=${PROFILE}"
} >> "${LOG_DIR}/cron-${PROFILE}.log" 2>&1
