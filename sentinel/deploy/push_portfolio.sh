#!/usr/bin/env bash
# Push the local portfolio payload to the droplet (SSH, never git — personal financial data).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PAYLOAD="$ROOT/runtime/portfolio_payload.json"
[ -f "$PAYLOAD" ] || { echo "no payload — run: python -m sentinel.sync publish"; exit 1; }
scp -i ~/.ssh/your_key "$PAYLOAD" user@your-droplet:/opt/jarvis-sentinel/runtime/
echo "pushed. droplet ingests it on its next cycle."
