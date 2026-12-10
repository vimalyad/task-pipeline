#!/bin/bash
# Cloudflare quick tunnel to the reverse proxy (pipeline-proxy, Caddy on 127.0.0.1:8081), which routes
# /mcp* to the MCP server (127.0.0.1:8090) and everything else to the API/dashboard (127.0.0.1:8080).
# Writes the public URL (atomically) for the API to show; the MCP endpoint is <url>/mcp.
OUT=/home/coder/pipeline/data/tunnel_url.txt
ORIGIN=${TUNNEL_ORIGIN:-http://127.0.0.1:8081}
/opt/pipeline-tools/cloudflared tunnel --no-autoupdate --url "$ORIGIN" 2>&1 | while IFS= read -r line; do
  echo "$line"
  url=$(echo "$line" | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | head -1)
  if [ -n "$url" ]; then
    echo "$url" > "$OUT.tmp" && mv -f "$OUT.tmp" "$OUT"
  fi
done
