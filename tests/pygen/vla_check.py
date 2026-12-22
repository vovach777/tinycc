#!/usr/bin/env python3
"""Variable length arrays: vla.c against gcc; stack.c: no room on the stack (frames,
arrays, alloca, va_start), and nothing left in the heap; the UB of vla_ub.c; jumps: a jump into
the scope of an array is an error exactly where gcc says so, the others give gcc's values.
usage: vla_check.py <tmpdir> <cc> <libpy.a> <LibPy root> <pymat> <py-tcc + arguments...>"""
import os
import resource
import subprocess
import sys

t, cc, stub, libpy, pymat, *pytcc = sys.argv[1:]
here = os.path.dirname(os.path.abspath(__file__))
env = dict(os.environ, PYTHONPATH=libpy)


def pygen(src, out):
    subprocess.run([*pytcc, src, stub, "-o", out + ".elf"], check=True)
    return subprocess.run([sys.executable, pymat, out + ".elf", "-o", out + ".py"],
                          capture_output=True, text=True)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)


def fail(msg):
    sys.exit(f"FAIL vla: {msg}")


r = pygen(f"{here}/vla.c", f"{t}/vla")
if r.returncode:
    fail(r.stderr)
subprocess.run([cc, "-w", "-O0", f"{here}/vla.c", "-o", f"{t}/vla_ref"], check=True)
got, want = run([sys.executable, f"{t}/vla.py"]), run([f"{t}/vla_ref"])
if got.stdout != want.stdout or got.returncode:
    fail(f"vla.c: want {want.stdout!r}\n got {got.stdout!r} {got.stderr[-300:]}")

r = pygen(f"{here}/stack.c", f"{t}/stack")
if r.returncode:
    fail(r.stderr)
subprocess.run([cc, "-w", "-O0", f"{here}/stack.c", "-o", f"{t}/stack_ref"], check=True)
hard = resource.getrlimit(resource.RLIMIT_STACK)[1]
resource.setrlimit(resource.RLIMIT_STACK, (1 << 28 if hard < 0 else min(hard, 1 << 28), hard))
LEAKS = """import runpy, sys
import libpy.alloc as al
live, H = set(), al.TLSFHeap
m, f = H.malloc, H.free
def malloc(s, n):
    p = m(s, n)
    live.add(p)
    return p
def free(s, p):
    live.discard(p)
    return f(s, p)
H.malloc, H.free = malloc, free
try:
    runpy.run_path(sys.argv[1], run_name="__main__")
except SystemExit as e:
    sys.exit(e.code or len(live) and f"{len(live)} blocks left in the heap")
"""
got, want = run([sys.executable, "-c", LEAKS, f"{t}/stack.py"]), run([f"{t}/stack_ref"])
if got.stdout != want.stdout or got.returncode or not want.stdout.endswith(" 0\n"):
    fail(f"stack.c: want {want.stdout!r}\n got {got.stdout!r} {got.stderr[-300:]}")

UB = ["of 0 elements", "of -1 elements", "of -3 elements", "of 0 elements",
      "the size does not fit",
      "longjmp to a setjmp in the scope of a variable length array that has been left",
      "out of memory: a variable length array of 4611686018427387904 bytes"]
r = pygen(f"{here}/vla_ub.c", f"{t}/vla_ub")
if r.returncode:
    fail(r.stderr)
for i, msg in enumerate(UB):
    r = run([sys.executable, f"{t}/vla_ub.py", str(i)])
    if msg not in r.stderr or not r.returncode or "not stopped" in r.stdout:
        fail(f"vla_ub.c {i}: want {msg!r}, got {r.stdout}{r.stderr[-300:]}")

JUMPS = """\
int f(int n){ int k=0; if(n>3) goto in; { int a[n]; a[0]=1; in: a[0]=2; k=a[0]; } return k; }
int f(int n){ switch(n){ int b[n+1]; case 5: b[0]=3; return b[0]; } return 0; }
int f(int n){ int a[n]; L: a[0]++; { int b[n]; b[0]=n--; if(b[0]>2) goto L; } return n; }
int f(int n){ L:; int a[n]; int b[n]; M: b[0]=n--; if(n>5) goto M; if(n>2) goto L; return n; }
int f(int n){ L:; int a[n]; if(n==4) goto M; int b[n]; M: a[0]=n--; return n; }
int f(int n){ { int a[n]; a[0]=1; } goto L; { int b[n]; L: b[0]=1; } return 1; }
int f(int n){ int a[n]; switch(n){ case 1: a[0]=1; break; case 2: { int b[n]; b[0]=2; break; } default: a[0]=3; } return a[0]; }
int f(int n){ int s=0; for(int i=0;i<n;i++){ int a[i+1]; a[i]=i; if(i==3) goto next; { int b[i+1]; b[i]=i; if(i==5) goto out; } next: s+=a[i]; } out: return s; }
int f(int n){ if(n) { int a[n]; a[0]=1; goto L; } { int b[3]; L: b[0]=1; } return 1; }
int f(int n){ { int a[n]; a[0]=1; goto L; } { int c[n]; c[0]=2; L: c[0]=1; } return 1; }
int f(int n){ int s=0; while(n>0){ int a[n]; a[0]=n; if(n&1){ n--; continue; } s+=a[0]; { int b[n]; b[0]=s; if(s>90) break; } n-=2; } return s; }
int f(int n){ int i=0; { int a[n]; L: a[0]=i; } if(i++<3) goto L; return i; }
int f(int n){ int i=0; for(;;){ if(i) goto L; { int a[n]; a[0]=1; L: a[0]=2; } if(i++>3) break; } return i; }
int f(int n){ int a[n]; a[0]=1; if(n>2){ int b[n]; b[0]=1; goto L; } a[0]=4; L: return a[0]; }
int f(int n){ switch(n){ case 1: { int b[n]; b[0]=3; return b[0]; } case 2: n++; { int b[n]; case 3: b[0]=1; } } return 0; }
int f(int n){ int a[n], *p=a; p[0]=7; do { int b[n]; b[0]=n; if(n==3) { p=a; goto M; } p[0]=b[0]; } while(--n>0); M: return p[0]; }
int f(int n){ return ({ int a[n]; a[0]=n; if(n>3) goto L; a[0]; }); L: return 1; }
""".splitlines()
errors = 0
for i, f in enumerate(JUMPS):
    src = f"{t}/vla_j.c"
    with open(src, "w") as fp:
        fp.write("int printf(const char *, ...);\n" + f + "\nint main(void) { int i; "
                 'for (i = 3; i < 8; i++) printf("%d ", f(i)); return 0; }\n')
    ok = not subprocess.run([cc, "-w", "-O0", src, "-o", f"{t}/vla_j"], capture_output=True).returncode
    r = pygen(src, f"{t}/vla_j")
    if ok != (not r.returncode) or not ok and "jump into the scope" not in r.stderr:
        fail(f"{f}\n gcc {'accepts' if ok else 'refuses'} it; pymat: {r.stderr or 'accepts'}")
    errors += not ok
    if ok:
        got, want = run([sys.executable, f"{t}/vla_j.py"]), run([f"{t}/vla_j"])
        if got.stdout != want.stdout:
            fail(f"{f}\n want {want.stdout} got {got.stdout}{got.stderr[-300:]}")
print(f"PASS vla: vla.c, stack.c as gcc, {len(UB)} UB cases stop, {len(JUMPS)} jumps as gcc ({errors} errors)")
