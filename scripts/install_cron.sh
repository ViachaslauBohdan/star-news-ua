#!/usr/bin/env bash

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_SCRIPT="${REPO_DIR}/scripts/cron_run_profile.sh"
NEWS_ENV="${REPO_DIR}/.env.news"
TMP_FILE="$(mktemp)"
MARKER_START="# >>> ua-stars-money-bot cron >>>"
MARKER_END="# <<< ua-stars-money-bot cron <<<"

if [[ ! -x "${RUN_SCRIPT}" ]]; then
  echo "Run script is missing or not executable: ${RUN_SCRIPT}" >&2
  exit 1
fi

EXISTING="$(mktemp)"
crontab -l > "${EXISTING}" 2>/dev/null || true

awk -v start="${MARKER_START}" -v end="${MARKER_END}" '
  $0 == start {skip=1; next}
  $0 == end {skip=0; next}
  !skip {print}
' "${EXISTING}" > "${TMP_FILE}"

cat >> "${TMP_FILE}" <<EOF
${MARKER_START}
SHELL=/bin/zsh
PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
*/15 * * * * cd "${REPO_DIR}" && "${RUN_SCRIPT}" stars
7-59/15 * * * * cd "${REPO_DIR}" && "${RUN_SCRIPT}" news "${NEWS_ENV}"
${MARKER_END}
EOF

crontab "${TMP_FILE}"
rm -f "${TMP_FILE}" "${EXISTING}"

echo "Installed cron schedule:"
echo " - stars: every 15 min"
echo " - news:  every 15 min (offset +7 min)"
