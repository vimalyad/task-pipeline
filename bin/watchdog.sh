#!/bin/bash
# G50 service watchdog (run by pipeline-watchdog.timer every 2 minutes). Writes data/watchdog/status.json, which the API turns
# into "service.failed" notifications. If the API itself is down and [notify] webhook_url is set, it posts there directly.
P=/home/coder/pipeline
OUT=$P/data/watchdog
mkdir -p "$OUT"
SERVICES="postgresql pipeline-kafka pipeline-temporal pipeline-api pipeline-worker pipeline-instruction-drafter pipeline-mcp pipeline-proxy pipeline-tunnel"
PREV="$OUT/status.json"
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
failed="{"
sep=""
for s in $SERVICES; do
  st=$(systemctl is-active "$s" 2>/dev/null)
  if [ "$st" != "active" ]; then
    # keep the first time this failure was seen, so one outage is one notification
    since=$(python3 -c "import json,sys;print(json.load(open('$PREV')).get('failed',{}).get('$s',''))" 2>/dev/null)
    [ -z "$since" ] && since=$now
    failed="$failed$sep\"$s\": \"$since\""
    sep=", "
  fi
done
failed="$failed}"
tmp=$(mktemp "$OUT/.status.XXXX")
printf '{"ts": "%s", "failed": %s}\n' "$now" "$failed" > "$tmp" && mv "$tmp" "$PREV"
if [ "$failed" != "{}" ] && ! systemctl is-active --quiet pipeline-api; then
  url=$(python3 -c "import tomllib;print(tomllib.load(open('$P/config/pipeline.toml','rb')).get('notify',{}).get('webhook_url',''))" 2>/dev/null)
  [ -n "$url" ] && curl -s -m 10 -H 'Content-Type: application/json' -d "{\"type\":\"notification.created\",\"payload\":{\"level\":\"error\",\"kind\":\"service.failed\",\"text\":\"services not active: $failed\"}}" "$url" >/dev/null
fi
exit 0
