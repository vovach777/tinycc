import sys; A=sys.argv[:]; sys.argv=["x","0","1"]; exec(open(__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "fuzz.py")).read()); rnd=random.Random(3); bad=n=0
for k in range(40000):
    ere=rnd.random()<.6; p=gen(rnd,ere).encode(); fl=(1 if ere else 0)|rnd.choice([0,0,2,4])
    t="".join(rnd.choice("aabbcA \n" if rnd.random()<.3 else "abc") for _ in range(rnd.randrange(0,9))).encode(); ef=rnd.choice([0,0,1,2,3])
    try: x=R.compile(p,fl)
    except R.Error: continue
    m=x.search(t,ef,False); g=x._leftmost(t,0,len(t),ef); n+=1
    if (m[0][0] if m else -1)!=g: bad+=1; print(p,fl,t,ef,m,g) if bad<5 else 0
print("leftmost: wrong %d of %d"%(bad,n))
