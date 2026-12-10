"""Compute each observable affine space in dual form, then invert its intersection cardinalities."""
from pathlib import Path
import json,sys,zlib

def impose(b,r):
    while r>1:
        i=r.bit_length()-1
        if i not in b:b[i]=r;return True
        r^=b[i]
    return r==0

def combine(vec,b):
    for i in sorted(b,reverse=True):
        if vec>>i&1:vec^=b[i]
    return vec

def solve(d):
    keys=list(d['patches']);n=len(keys);base=int.from_bytes(bytes.fromhex(d['initial']),'little')
    ds=[]
    for k in keys:
        v=0
        for a in d['patches'][k]:v^=1<<a
        ds.append(v)
    readings=[]
    for r in d['receipts']:
        def crc(v):return zlib.crc32(bytes((v>>(j*8))&255 for j in r['bytes']))
        init=crc(base);influence=[crc(v^base)^init for v in ds]
        for bit in range(32):
            if r['mask']>>bit&1:readings.append((r['recorder'],r['cut'],[v>>bit&1 for v in influence],(r['value']^init)>>bit&1))
    systems=[]
    for lid,l in enumerate(d['leases'].values()):
        cuts={}
        for i,(k,term,who) in enumerate(d['journal'],1):
            if l[term]==who:cuts.setdefault(k,i)
        first=[cuts.get(k,10**9) for k in keys]
        rows=[(g,(sum(u<<j for j,u in enumerate(live) if first[j]<=t)<<1)|value) for g,t,live,value in readings]
        for suspect in {g for g,_ in rows} or {None}:
            b={}
            if all(impose(b,r) for g,r in rows if g!=suspect):systems.append((lid,first,b))
    result={}
    for q in d['queries']:
        cells=q['cells'];m=len(cells);families={}
        for lid,first,eq in systems:
            b={k+m:((v>>1)<<(m+1))|(v&1) for k,v in eq.items()}
            for j,(t,a) in enumerate(cells):
                row=sum((pat>>a&1)<<i for i,pat in enumerate(ds) if t>=first[i])
                impose(b,(row<<(m+1))|(1<<(j+1))|(base>>a&1))
            view={k:v for k,v in b.items() if k<=m}
            # Canonical equations enable merging device explanations and identical lease effects.
            canon=tuple(sorted((combine(v^(1<<k),view)^(1<<k)) for k,v in view.items()))
            families[canon]=families.get(canon,0)|(1<<lid)
        forms=list(families);K=len(forms);shares=[families[x] for x in forms]
        sizes=[0]*(1<<K);allbits=(1<<m)-1;always=allbits;maybe=0
        for rs in forms:
            b={x.bit_length()-1:x for x in rs}
            for i in range(m):
                v=combine(1<<(i+1),b)
                if v!=1:always&=~(1<<i)
                if v!=0:maybe|=1<<i
        def dfs(mask,i,b):
            sizes[mask]=1<<(m-len(b))
            for j in range(i,K):
                more=b.copy()
                if all(impose(more,r) for r in forms[j]):dfs(mask|(1<<j),j+1,more)
        dfs(0,0,{})
        for j in range(K):
            bit=1<<j
            for p in range(0,1<<K,bit*2):
                for k in range(p,p+bit):sizes[k]-=sizes[k+bit]
        hist=[0]*len(d['leases'])
        for k,c in enumerate(sizes):
            if not k or not c:continue
            labels=0
            for j,share in enumerate(shares):
                if k>>j&1:labels|=share
            hist[labels.bit_count()-1]+=c
        result[q['id']]=dict(distinct=str(sum(hist)),lease_histogram=list(map(str,hist)),
                             always=[i for i in range(m) if always>>i&1],sometimes=[i for i in range(m) if (maybe&~always)>>i&1])
    return result

if __name__=='__main__':Path(sys.argv[2]).write_text(json.dumps(solve(json.loads(Path(sys.argv[1]).read_text()))))
