#!/bin/bash
set -euo pipefail
PROJECT_DIR="${PROJECT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
RECORDINGS_DIR="${PROJECT_DIR}/recordings"
mkdir -p "$RECORDINGS_DIR"
NAME="${1:-}"
TIMESTAMP=$(date -u +%Y%m%d_%H%M%S)
if [ -n "$NAME" ]; then
    CAST_FILE="${RECORDINGS_DIR}/${NAME}.cast"
    if [ -f "$CAST_FILE" ]; then
        echo "WARNING: ${CAST_FILE} already exists — appending timestamp to avoid overwriting."
        CAST_FILE="${RECORDINGS_DIR}/${NAME}_${TIMESTAMP}.cast"
    fi
else
    CAST_FILE="${RECORDINGS_DIR}/mcig_demo_${TIMESTAMP}.cast"
fi
RAW_CAST_FILE="${CAST_FILE}.raw"

REDACT_CONFIG="${PROJECT_DIR}/scripts/.redact_local.sh"
if [ ! -f "$REDACT_CONFIG" ]; then
    echo "FATAL: ${REDACT_CONFIG} not found. Cannot verify redaction rules. Aborting before start." >&2
    exit 1
fi
source "$REDACT_CONFIG"

if ! command -v gitleaks &> /dev/null; then
    echo "FATAL: gitleaks not found. Cannot verify recording is clean. Aborting before start." >&2
    exit 1
fi

echo "=== Starting asciinema recording ==="
echo "Press Ctrl+D or type 'exit' when the demo is complete."
echo ""
asciinema rec "$RAW_CAST_FILE"
echo ""
echo "=== Recording stopped. Running active inline redactions... ==="

TMP_FILE="${RAW_CAST_FILE}.tmp"
cp "$RAW_CAST_FILE" "$TMP_FILE"

for i in "${!ALLOWLIST_EMAILS[@]}"; do
    addr="${ALLOWLIST_EMAILS[$i]}"
    token="XALLOWLISTTOKEN${i}X"
    sed -i "s/${addr//./\\.}/${token}/g" "$TMP_FILE"
done

for addr in "${REDACT_FULL_EMAILS[@]}"; do
    sed -i "s/${addr//./\\.}/[REDACTED_EMAIL]/g" "$TMP_FILE"
done

sed -i -E "s/${REDACT_PARTIAL_LOCALPART}(\+[A-Za-z0-9]+)?@gmail\.com/XDENYLIST_ENTRY_22TOKENSTART\1XDENYLIST_ENTRY_22TOKENEND/gi" "$TMP_FILE"

sed -E \
  -e 's/AKIA[0-9A-Z]{16}/[REDACTED_AWS_ACCESS_KEY]/g' \
  -e 's/ASIA[0-9A-Z]{16}/[REDACTED_AWS_TEMP_KEY]/g' \
  -e 's/(aws_secret_access_key|aws_session_token|SecretAccessKey|SessionToken)[[:space:]]*=[[:space:]]*"[^"]+"/\1 = "[REDACTED]"/gi' \
  -e 's/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/[REDACTED_EMAIL]/g' \
  "$TMP_FILE" > "$CAST_FILE"

sed -i -E "s/XDENYLIST_ENTRY_22TOKENSTART(\+[A-Za-z0-9]*)?XDENYLIST_ENTRY_22TOKENEND/[REDACTED]\1@gmail.com/g" "$CAST_FILE"

for i in "${!ALLOWLIST_EMAILS[@]}"; do
    addr="${ALLOWLIST_EMAILS[$i]}"
    token="XALLOWLISTTOKEN${i}X"
    sed -i "s/${token}/${addr}/g" "$CAST_FILE"
done
rm -f "$TMP_FILE" "$RAW_CAST_FILE"

echo "=== Inline redaction complete. Running secret scan... ==="
if gitleaks detect --no-git --source "$CAST_FILE" --no-banner; then
    echo ""
    echo "=== Secret scan clean. Recording ready for self-hosting. ==="
    echo "Cast file: ${CAST_FILE}"
else
    echo ""
    echo "!!! SECRET SCAN FAILED — recording flagged, do not publish. !!!"
    echo "Review ${CAST_FILE} manually."
    exit 1
fi
