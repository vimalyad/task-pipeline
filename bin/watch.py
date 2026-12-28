#!/usr/bin/env python3
"""Poll every 60 s for up to 9 min; exit early on a notable change. Read-only (keeps a small state file)."""
import json, subprocess, urllib.request, time, datetime, os, sys
STATE = '/home/coder/pipeline/data/watch_state.json'
env = dict(l.strip().split('=', 1) for l in open('/home/coder/.config/evals/pipeline.env') if '=' in l)
B = 'http://127.0.0.1:8081'
ck = None
def login():
    global ck
    r = urllib.request.urlopen(urllib.request.Request(B + '/api/login', data=json.dumps({'username': env['DASHBOARD_USER'], 'password': env['DASHBOARD_PASSWORD']}).encode(), headers={'Content-Type': 'application/json'}), timeout=30)
    ck = r.headers.get('Set-Cookie', '').split(';')[0]
def get(p):
    with urllib.request.urlopen(urllib.request.Request(B + p, headers={'Cookie': ck}), timeout=30) as x: return json.loads(x.read())
def sql(q):
    # over TCP as the pipeline's own role, so it works wherever PostgreSQL runs (package or container)
    env = dict(l.strip().split("=", 1) for l in open("/home/coder/.config/evals/pipeline.env") if "=" in l and not l.startswith("#"))
    return subprocess.run(['psql', '-h', '127.0.0.1', '-U', 'pipeline', '-d', 'pipeline', '-At', '-F', '|', '-c', q], capture_output=True, text=True,
                          env={**os.environ, "PGPASSWORD": env.get("PG_PASSWORD", "").strip("'\"")}).stdout.strip()

def snap():
    s = {'tasks': {}, 'svc_bad': [], 'notif': [], 'err_ev': ''}
    svc = subprocess.run('for s in postgresql pipeline-kafka pipeline-temporal pipeline-api pipeline-worker pipeline-mcp pipeline-proxy pipeline-tunnel; do printf "%s=%s " $s $(systemctl is-active $s); done', shell=True, capture_output=True, text=True).stdout
    s['svc_bad'] = [x for x in svc.split() if not x.endswith('=active')]
    try:
        s['spend'] = float(sql("select coalesce(sum(usd),0) from costs where billed") or 0)
    except Exception: s['spend'] = 0.0
    try:
        login()
        s['paused'] = get('/api/meta').get('global_paused')
        for f in get('/api/families'):
            fid = str(f.get('id', ''))
            if f.get('legacy') or fid.startswith('dryrun-'): continue
            if f.get('status') in ('final', 'dropped', 'failed', 'rejected') and fid not in prev.get('tasks', {}): continue
            last = sql(f"select extract(epoch from max(ts)) from events where family_id='{fid}'")
            s['tasks'][fid] = {'stage': f.get('stage'), 'status': f.get('status'), 'holds': sorted(h.get('kind') for h in (f.get('holds') or [])), 'last': float(last or 0)}
        n = get('/api/notifications?unread=1&limit=50')
        s['notif'] = sorted(str(x.get('id')) for x in (n if isinstance(n, list) else n.get('items', []))
                            if x.get('level') in ('warn', 'error') and not str(x.get('family_id') or '').startswith('dryrun-'))
    except Exception as e:
        s['api_error'] = repr(e)[:200]
    s['err_ev'] = sql("select count(*)::text from events where family_id not like 'dryrun-%' and (type like '%error%' or type like '%failed%' or type='family.hold')")
    return s

prev = json.load(open(STATE)) if os.path.exists(STATE) else {}
stale_reported = set(prev.get('stale_reported', []))
first = not prev
deadline = time.time() + (float(sys.argv[1]) if len(sys.argv) > 1 else 9 * 60)
while True:
    cur = snap()
    msgs = []
    if cur.get('api_error'): msgs.append('API error: ' + cur['api_error'])
    if cur['svc_bad']: msgs.append('services not active: ' + ' '.join(cur['svc_bad']))
    if not first:
        if cur.get('paused') != prev.get('paused'): msgs.append(f"global paused {prev.get('paused')} -> {cur.get('paused')}")
        for fid, t in cur['tasks'].items():
            p = prev.get('tasks', {}).get(fid)
            if not p: msgs.append(f'new task {fid} stage={t["stage"]}'); continue
            if (t['stage'], t['status']) != (p['stage'], p['status']): msgs.append(f'{fid}: {p["stage"]}/{p["status"]} -> {t["stage"]}/{t["status"]}')
            new_h = set(t['holds']) - set(p['holds'])
            if new_h: msgs.append(f'{fid}: new hold {sorted(new_h)}')
        if cur['spend'] - prev.get('spend_base', cur['spend']) > 5: msgs.append(f"spend up: ${prev.get('spend_base'):.2f} -> ${cur['spend']:.2f}")
        nn = set(cur['notif']) - set(prev.get('notif', []))
        if nn: msgs.append(f'new warn/error notifications: {sorted(nn)}')
        if cur['err_ev'] and cur['err_ev'] != prev.get('err_ev'): msgs.append(f"new error/failed/hold event id {cur['err_ev']}")
    now = time.time()
    for fid, t in cur['tasks'].items():
        if t['status'] in ('final', 'dropped', 'failed', 'rejected') or t['holds']: continue
        key = f'{fid}@{int(t["last"])}'
        if t['last'] and now - t['last'] > 45 * 60 and key not in stale_reported:
            msgs.append(f'{fid}: no events for {int((now - t["last"]) / 60)} min at stage {t["stage"]}')
            stale_reported.add(key)
    base = prev.get('spend_base', cur['spend']) if not first else cur['spend']
    if msgs or first or time.time() > deadline:
        st = dict(cur); st['stale_reported'] = sorted(stale_reported)[-50:]
        st['spend_base'] = cur['spend'] if (msgs or first) else base
        json.dump(st, open(STATE, 'w'))
        ts = datetime.datetime.now(datetime.timezone.utc).strftime('%H:%M:%S')
        print(ts, 'spend $%.2f' % cur['spend'], '|', '; '.join(f"{k[:24]}={v['stage']}{'/' + ','.join(v['holds']) if v['holds'] else ''}" for k, v in cur['tasks'].items()))
        if first: print('BASELINE')
        elif msgs: print('CHANGE:\n  ' + '\n  '.join(msgs))
        else: print('NO CHANGE')
        sys.exit(0)
    time.sleep(60)
