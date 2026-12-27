"""fuzz.py COUNT SEED [back]: lib/py/libpy/regex.py against the regcomp of the host (glibc; it hangs on some)."""
import ctypes, random, sys, collections, time
sys.path.insert(0,__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "../../lib/py/libpy")); import regex as R
class RM(ctypes.Structure): _fields_=[("so",ctypes.c_int),("eo",ctypes.c_int)]
L=ctypes.CDLL(None)
def ref(p,flags,t,ef,nm=6):
    r=ctypes.create_string_buffer(128); e=L.regcomp(r,p,flags)
    if e: return ("err",e)
    m=(RM*nm)(); e=L.regexec(r,t,nm,m,ef); ns=int.from_bytes(r.raw[48:56],"little"); L.regfree(r)
    return ("no",) if e else [(x.so,x.eo) for x in m[:min(nm,ns+1)]]
def our(p,flags,t,ef):
    try: x=R.compile(p,flags)
    except R.Error as e: return ("err",e.code)
    m=x.search(t,ef)
    return ("no",) if m is None else [tuple(g) for g in m][:6]
def gen(rnd,ere,d=0):
    o=lambda c:c if ere else "\\"+c
    def atom():
        k=rnd.random()
        if k<.5: return rnd.choice("abc")
        if k<.58: return "."
        if k<.70: return rnd.choice(["[ab]","[^a]","[[:alpha:]]","[b-c]","[]a]","[^]b]","[a-]","[[.a.]]","[[=b=]c]","[[:digit:]_]"])
        if k<.76: return rnd.choice(["^","$","\\<","\\>","\\b","\\B","\\w","\\W","\\s","\\S"])
        if k<.78 and BACK: return "\\1"
        if d<3: return o("(")+gen(rnd,ere,d+1)+o(")")
        return "b"
    def piece():
        a=atom(); k=rnd.random()
        if k<.18: a+="*"
        elif k<.25: a+=o("+")
        elif k<.32: a+=o("?")
        elif k<.38: a+=(rnd.choice(["{2}","{1,2}","{0,1}","{2,}","{,2}"]) if ere else rnd.choice(["\\{2\\}","\\{1,2\\}","\\{0,1\\}","\\{2,\\}"]))
        return a
    b=["".join(piece() for _ in range(rnd.choice([0,1,1,2,2,3]))) for _ in range(rnd.choice([1,1,1,2,3]))]
    return o("|").join(b)
BACK=len(sys.argv)>3; N=int(sys.argv[1]); rnd=random.Random(int(sys.argv[2])); C=collections.Counter(); show=collections.Counter()
t0=time.time()
import signal
def al(*a): raise TimeoutError
signal.signal(signal.SIGALRM,al)
for k in range(N):
    ere=rnd.random()<.6; p=gen(rnd,ere).encode(); fl=(1 if ere else 0)|(2 if rnd.random()<.15 else 0)|(4 if rnd.random()<.15 else 0)
    if rnd.random()<.08:
        i=rnd.randrange(len(p)+1); p=p[:i]+rnd.choice([b"[",b"(",b"\\",b"{",b"*",b")",b"\\(",b"\\)",b"{1",b"[a",b"[[:foo:]]",b"[z-a]",b"\\{2",b"+",b"]",b"}"])+p[i:]
    t="".join(rnd.choice("aabbcA \n" if rnd.random()<.3 else "abc") for _ in range(rnd.randrange(0,9))).encode(); ef=rnd.choice([0,0,0,0,1,2,3])
    a=ref(p,fl,t,ef); signal.alarm(2)
    try: b=our(p,fl,t,ef)
    except TimeoutError: print('SLOW',p,fl,t); continue
    finally: signal.alarm(0)
    kind="same" if a==b else "error" if "err" in (a[0],b[0]) else "span" if a[0]!=b[0] else "groups"
    C[kind]+=1
    if kind!="same" and show[kind]<6: show[kind]+=1; print(kind,p,fl,t,ef,"glibc",a,"our",b)
print(dict(C),"%.1f s"%(time.time()-t0))
