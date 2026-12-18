#!/usr/bin/env bash
# Start the example connector image with throwaway settings and check that /health answers.
# Usage: bash scripts/docker-smoke.sh <image>
set -euo pipefail
image="$1"
name="silon-mcp-smoke-$$"
docker run -d --rm --name "$name" -p 127.0.0.1:18000:8000 \
  -e PUBLIC_URL=https://connector.example.com \
  -e GOOGLE_CLIENT_ID=smoke-id \
  -e GOOGLE_CLIENT_SECRET=smoke-secret \
  -e ALLOWED_DOMAINS=example.com \
  -e ALLOWED_REDIRECT_URIS=https://claude.ai/api/mcp/auth_callback \
  "$image" >/dev/null
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 30); do
  if body=$(curl -fsS --max-time 2 http://127.0.0.1:18000/health 2>/dev/null); then
    echo "health: $body"
    status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 -X POST http://127.0.0.1:18000/mcp \
      -H 'Host: connector.example.com')
    if [ "$status" != "401" ]; then
      echo "expected 401 from /mcp without a token, got $status" >&2
      exit 1
    fi
    exit 0
  fi
  sleep 1
done
echo "the container did not answer /health" >&2
docker logs "$name" >&2 || true
exit 1
