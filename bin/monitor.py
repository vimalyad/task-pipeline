#!/usr/bin/env python3
"""Compact health/progress snapshot for the coordinator's monitoring loop. Read-only."""
import os, json, subprocess, urllib.request, http.cookiejar, datetime
env = dict(l.strip().split('=', 1) for l in open('/home/coder/.config/evals/pipeline.env') if '=' in l)
B = 'http://127.0.0.1:8081'
r = urllib.request.urlopen(urllib.request.Request(B + '/api/login', data=json.dumps({'username': env['DASHBOARD_USER'], 'password': env['DASHBOARD_PASSWORD']}).encode(), headers={'Content-Type': 'application/json'}))
ck = r.headers.get('Set-Cookie', '').split(';')[0]
def get(p):
    with urllib.request.urlopen(urllib.request.Request(B + p, headers={'Cookie': ck}), timeout=30) as x: return json.loads(x.read())
def sql(q):
    # over TCP as the pipeline's own role, so it works wherever PostgreSQL runs (package or container)
    env = dict(l.strip().split("=", 1) for l in open("/home/coder/.config/evals/pipeline.env") if "=" in l and not l.startswith("#"))
    return subprocess.run(['psql', '-h', '127.0.0.1', '-U', 'pipeline', '-d', 'pipeline', '-At', '-F', '|', '-c', q], capture_output=True, text=True,
                          env={**os.environ, "PGPASSWORD": env.get("PG_PASSWORD", "").strip("'\"")}).stdout.strip()
now = datetime.datetime.now(datetime.timezone.utc)
meta = get('/api/meta')
print('time', now.strftime('%H:%M UTC'), '| paused', meta.get('global_paused'), '| max_active', meta.get('max_active_families'))
svc = subprocess.run('for s in postgresql pipeline-kafka pipeline-temporal pipeline-api pipeline-worker pipeline-mcp pipeline-proxy pipeline-tunnel; do printf "%s=%s " $s $(systemctl is-active $s); done', shell=True, capture_output=True, text=True).stdout
bad = [x for x in svc.split() if not x.endswith('=active')]
print('services', 'ALL OK' if not bad else 'DOWN: ' + ' '.join(bad))
print('billed spend $' + sql("select round(coalesce(sum(usd),0)::numeric,2) from costs where billed"), '| reserved $' + (sql("select round(coalesce(sum(amount),0)::numeric,2) from budget_reservations where settled_at is null") or '?'))
for f in get('/api/families'):
    if f.get('legacy') or str(f.get('id', '')).startswith('dryrun-') or f.get('status') in ('final', 'dropped', 'failed', 'rejected'): continue
    fid = f['id']
    holds = [h.get('kind') + ':' + (h.get('note') or '')[:80] for h in (f.get('holds') or [])]
    last = sql(f"select type, ts from events where family_id='{fid}' order by ts desc limit 1")
    print(f"TASK {fid} status={f.get('status')} stage={f.get('stage')} tier={f.get('tier')} spend=${f.get('spend_usd', f.get('spend'))} holds={holds or '-'}")
    print('   last event:', last)
    errs = sql(f"select ts::time(0), type, left(payload::text,160) from events where family_id='{fid}' and (type like '%error%' or type like '%failed%' or type='family.hold') order by ts desc limit 3")
    if errs: print('   recent problems:\n     ' + errs.replace('\n', '\n     '))
n = get('/api/notifications?unread=1&limit=20')
for x in (n if isinstance(n, list) else n.get('items', []))[:8]:
    if x.get('level') in ('warn', 'error') and not str(x.get('family_id') or '').startswith('dryrun-'): print('NOTIFY', x.get('level'), x.get('kind'), x.get('family_id'), (x.get('text') or '')[:140])
q = get('/api/queue'); print('queue', len(q['items']), 'waiting; next:', q['items'][0]['title'] if q['items'] else '-')
j = subprocess.run("sudo journalctl -u pipeline-worker -u pipeline-api --since '-11 min' --no-pager -p err | tail -5", shell=True, capture_output=True, text=True).stdout.strip()
if j and 'No entries' not in j: print('journal errors:\n' + j[-1200:])
