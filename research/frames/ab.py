import subprocess, sys, os, time, resource, statistics as st, marshal, hashlib
P, W = sys.argv[1:3]; N = int(sys.argv[3]); B = ("pygen", "stack-frames")
E = {"sqlite": W + "/sqlite3/sqlite3.elf", "ffmpeg": W + "/ffmpeg/build/ffmpeg", "tcc": W + "/tcc.elf", "speedtest": "/tmp/sq3/table.elf"}
def run(cmd, env, inp=None):
    r, w = os.pipe(); t = time.time()
    p = subprocess.Popen(cmd, env=env, stdin=open(inp) if inp else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT); out = p.stdout.read(); _, s, u = os.wait4(p.pid, 0)
    return u.ru_utime + u.ru_stime, u.ru_maxrss >> 10, s, out
def env(b): return dict(os.environ, PYTHONPATH=f"{P}/{b}/lib/py")
print("%-10s %-13s %8s %8s %9s %s" % ("program", "", "pymat s", "MB", "text MB", "frames: stack / heap"))
for n, e in E.items():
    for b in B:
        if not os.path.exists(f"{n}_{b}.m"):
            if not os.path.exists(f"{n}_{b}.py"): run([sys.executable, f"{P}/{b}/tools/pymat.py", e, "-o", f"{n}_{b}.py"], env(b))
            subprocess.run([sys.executable, "-c", f"import marshal;marshal.dump(compile(open('{n}_{b}.py').read(),'{n}','exec'),open('{n}_{b}.m','wb'))"])
        open(f"{n}_{b}_r.py", "w").write(f"import marshal\nexec(marshal.load(open('{n}_{b}.m','rb')))\n")
open("big.c", "w").write("".join(f"int f{i}(int a) {{ int b[4]; b[a & 3] = a * {i}; for (int i = 0; i < a; i++) b[i & 3] += i; return b[1]; }}\n" for i in range(400)))
open("q.sql", "w").write("create table t(a,b,c); insert into t select value, value*7%1000, 'x'||value from generate_series(1,6000); create index i on t(b); select sum(a), count(distinct b) from t; select b, count(*) from t group by b having count(*)>5 order by 2,1 limit 5; select sum(length(c)) from t where b between 100 and 500; with recursive r(n) as (select 1 union all select n+1 from r where n<3000) select sum(n) from r;")
J = {"speedtest main 1": ("speedtest", ["--testset", "main", "--size", "1", ":memory:"], None), "sqlite sql": ("sqlite", [":memory:"], "q.sql"),
     "ffmpeg h264 12 frames": ("ffmpeg", ["-v", "error", "-i", "/tmp/kt/a.264", "-frames:v", "12", "-f", "rawvideo", "-"], None),
     "ffmpeg jpg+scale": ("ffmpeg", ["-v", "error", "-i", "/tmp/kt/x.jpg", "-vf", "scale=400:300", "-f", "rawvideo", "-"], None),
     "tcc 400 functions": ("tcc", ["-nostdinc", "-c", "big.c", "-o", "big.o"], None)}
for k, (n, a, i) in J.items():
    T = {b: [] for b in B}; M = {}; O = {}
    for j in range(N):
        for b in B if j % 2 else B[::-1]:
            t, m, s, o = run([sys.executable, f"{n}_{b}_r.py", *a], env(b), i); T[b].append(t); M[b] = m
            O[b] = (s, hashlib.md5(b"\n".join(l for l in o.split(b"\n") if b"...." not in l and b"TOTAL" not in l)).hexdigest()[:8])
    x, y = (st.median(T[b]) for b in B)
    q = sorted(T[B[0]])[N//4], sorted(T[B[1]])[N//4]
    d = sorted(b / a - 1 for a, b in zip(T[B[0]], T[B[1]]))
    print("%-22s median %5.2f -> %5.2f  %+5.1f%% | quarter %+5.1f%% | best %+5.1f%% | pairs %+5.1f%% (%+.0f..%+.0f) | MB %d -> %d %s" % (k, x, y, (y/x-1)*100, (q[1]/q[0]-1)*100, (min(T[B[1]])/min(T[B[0]])-1)*100, st.median(d)*100, d[N//4]*100, d[-N//4]*100, M[B[0]], M[B[1]], "same" if O[B[0]] == O[B[1]] else O), flush=True)
