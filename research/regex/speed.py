import sys,time,random
sys.path.insert(0,__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "../../lib/py/libpy")); import regex as R
random.seed(1); t=b" ".join(random.choice([b"foo",b"bar12",b"hello",b"zzz",b"a.b"]) for _ in range(200000)); L=t.split(b" z"); print(len(t),len(L))
for p in (b"bar[0-9]+x",b"hello",b"(foo|zz+) bar",b"^a.*b$",b".*zzz.*foo.*x9",b"(a*)*b",b"[[:alpha:]]+9",b"(a|b)*c|d"):
    r=R.compile(p,1); a=time.time(); n=sum(r.search(l,0,False) is not None for l in L); b=time.time(); r.search(t,0,False); print(p,"lines %.2f s, %d; one long line %.2f s"%(b-a,n,time.time()-b),flush=True)
x=R.compile(b"((a*)*)*b",1); a=time.time(); x.search(b"a"*3000); print("evil %.2f"%(time.time()-a))
x=R.compile(b"(([a-z]+)[ .0-9]*)*",1); a=time.time(); print(x.search(t[:100000])[:3], "groups over 100 KB %.2f"%(time.time()-a))
