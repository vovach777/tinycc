"""test.py FOLDER: vos.pyz and its packages, as somebody from outside uses them."""
import os, shutil, subprocess, sys, tarfile, tempfile, time
SRC = os.path.abspath(sys.argv[1]); D = tempfile.mkdtemp(); bad = 0
for f in os.listdir(SRC):
    if f.endswith((".pyz", ".vpk")): shutil.copy(f"{SRC}/{f}", D)


def vos(*a, stdin=None, cwd=D):
    t = time.time()
    p = subprocess.run([sys.executable, "-I", D + "/vos.pyz", *a], cwd=cwd, input=stdin, capture_output=True, timeout=120)
    return p.returncode, p.stdout.decode(), p.stderr.decode(), time.time() - t


def ok(name, got, want):
    global bad
    good = want(got) if callable(want) else got[:len(want)] == want
    bad += not good
    print("ok  " if good else "FAIL", name, "" if good else got, flush=True)


C = r"""cat > a.c <<'X'
#include <stdio.h>
int main(void) { int a, b; while (scanf("%d %d", &a, &b) == 2) printf("%d\n", a * b); return 5; }
X
"""
ok("files and the directory stay", vos("mkdir -p w/d; cd w; echo one > f; ln f g; ln -s f s; chmod 700 f")[:1] + vos("pwd; echo two >> g; cat s; ls -l f | cut -c1-20")[:2], (0, 0, "/root/w\none\ntwo\n-rwx------    2     \n"))
ok("links are links after a restart", vos("echo three >> f; tail -1 g; readlink s"), (0, "three\nf\n"))
ok("deleted files of the system stay deleted", vos("rm /bin/bc; mv /bin/cc /bin/c9")[:1] + vos("ls /bin/bc; c9 -v")[:2] + vos("mv /bin/c9 /bin/cc")[:1], lambda r: r[0] == r[1] == r[3] == 0 and r[2].startswith("tcc version"))
ok("the system itself is not in the file", (tarfile.open(D + "/vos.tar").getnames(),), lambda r: not any(n.startswith(("usr/", "bin/ls")) for n in r[0]) and "root/w/f" in r[0])
ok("status and stderr", vos("echo e >&2; exit 7"), (7, "", "e\n"))
ok("tcc and scanf", vos(C + "tcc a.c -o a && echo 6 7 8 9 | ./a"), (5, "42\n72\n"))
ok("a program that needs nothing", vos("-n", "echo 'int main(){return 3;}' > m.c; cc m.c -o m; ./m; echo $?; echo 'int main(int c,char**v){return v[1][0];}' > m.c; cc m.c -o m; ./m A; echo $?")[:2], (0, "3\n65\n"))
ok("getopt and regex", vos("-n", r"""cat > g.c <<'X'
#include <stdio.h>
#include <unistd.h>
#include <regex.h>
#include <sys/wait.h>
int main(int c, char **v)
{
    int o, st; regex_t r; regmatch_t m[2];
    while ((o = getopt(c, v, "e:v")) != -1)
        if (o == 'e') { o = regcomp(&r, optarg, REG_EXTENDED); if (o) return o; }
    fflush(stdout);
    if (!fork()) { printf("child %d %d\n", regexec(&r, "no", 0, 0, 0), optind); regfree(&r); optind = 9; fflush(stdout); _exit(5); }
    wait(&st);
    for (; optind < c; optind++)
        if (!regexec(&r, v[optind], 2, m, 0)) printf("%s %d-%d\n", v[optind], (int)m[1].rm_so, (int)m[1].rm_eo);
    return WEXITSTATUS(st);
}
X
cc g.c -o g && ./g -v x12y -e '([0-9]+)y' nothing a7y""")[:3], (5, "child 1 4\nx12y 1-3\na7y 1-2\n", ""))
n = [m for m in tarfile.open(D + "/vos.tar").getnames() if m.startswith(".vos/code")]
ok("its code is kept", (len(n),), (1,))
a = vos("echo 2 3 | ./a"); ok("and used", a, (5, "6\n"))
ok("a rebuilt program is new", vos("sed -i 's/a \\* b/a - b/' a.c; tcc a.c -o a; echo 9 4 | ./a"), (5, "5\n"))
ok("a copy of a program runs", vos("cp a z; mv a y; echo 9 4 | ./z; cp /bin/sqlite3 q; ./q :memory: 'select 2+2'"), (0, "5\n4\n"))
n = [m for m in tarfile.open(D + "/vos.tar").getnames() if m.startswith(".vos/code")]
ok("the code of the old one is gone", (len(n),), (1,))
ok("a foreign ELF file", vos("printf '\\177ELFxxxxxxxxxxxxxxxxxxxx' > e; chmod +x e; ./e; echo $?"), lambda r: r[1].strip() in ("126", "127", "2") and "Traceback" not in r[2])
ok("a job in the background ends with its command", vos("sleep 100 & echo started"), lambda r: r[1] == "started\n" and r[3] < 3)
ok("an endless loop under timeout", vos("timeout 1 sh -c 'while :; do :; done'; echo $?"), lambda r: r[1] == "143\n" and r[3] < 4)
open(D + "/in put.txt", "w").write("3\n1\n2\n")
ok("a file in and a file out", vos("--put", "in put.txt", "--get", "out", "sort 'in put.txt' > out")[:1] + (open(D + "/out").read(),), (0, "1\n2\n3\n"))
os.mkdir(D + "/res")
ok("a file out into a folder", vos("--put", "in put.txt=/tmp/i", "--get", "/tmp/i=res/", "--get", "/tmp/i=res/two", "true")[:1] + (sorted(os.listdir(D + "/res")),), (0, ["i", "two"]))
ok("no such file to get", vos("--get", "/nothing", "true"), lambda r: r[0] == 125 and "nothing" in r[2] and "Traceback" not in r[2])
ok("stdin", vos("-i", "wc -l", stdin=b"1\n2\n"), (0, "2\n"))
ok("line by line", vos(stdin=b"cd /tmp\npwd\nexit\n"), (0, "/tmp\n"))
ok("nothing kept", vos("-n", "touch /tmp/nk")[:1] + vos("ls /tmp/nk")[:1], (0, 1))
os.mkdir(D + "/alone"); shutil.copy(D + "/vos.pyz", D + "/alone")
p = subprocess.run([sys.executable, D + "/alone/vos.pyz", "echo a | tr a b; ffmpeg"], cwd=D + "/alone", capture_output=True, text=True)
ok("the base alone", (p.returncode, p.stdout, p.stderr), (127, "b\n"))
shutil.copy(D + "/vos.tar", D + "/alone/vos.tar"); p = subprocess.run([sys.executable, "vos.pyz", "echo 9 4 | /root/w/z"], cwd=D + "/alone", capture_output=True, text=True)
ok("a session without its packages", (p.returncode, p.stdout), (5, "5\n"))
P = """import sys; sys.path.insert(0, 'vos.pyz')
import vos
s = vos.Session('py.tar'); s.write('t.c', '#include <stdio.h>\\nint main(){puts("hi");}'); r = s.run('cc t.c -o t && ./t'); print(r.code, r.text, r.errors)
for i in range(30): r = s.run('sleep 50 & echo %d | cat' % i)
print(r.text, s.read('t.c')[:8], s.run('cat', stdin='abc').out)
t = open('py.tar', 'ab'); t.write(b'x'); t.close()
try: s.run('true')
except vos.Error as e: print('told')
"""
p = subprocess.run([sys.executable, "-c", P], cwd=D, capture_output=True, text=True)
ok("from Python", (p.stdout + p.stderr,), ("0 hi\n \n29\n b'#include' b'abc'\ntold\n",))
if os.path.exists("/tmp/kt/x.jpg"):
    ok("the three together", vos("--put", "/tmp/kt/x.jpg", r"""cat > avg.c <<'X'
#include <stdio.h>
int main(void) { long s[3] = {0}, i; int c; for (i = 0; (c = getchar()) != EOF; i++) s[i % 3] += c;
  for (int k = 0; k < 3; k++) printf("insert into t values('%c', %ld);\n", "rgb"[k], s[k] / (i / 3)); return 0; }
X
tcc avg.c -o avg && sqlite3 p.db 'create table t(c, v)' && ffmpeg -v error -i x.jpg -f rawvideo -pix_fmt rgb24 - | ./avg | sqlite3 p.db; sqlite3 p.db 'select * from t'"""), (0, "r|111\ng|117\nb|127\n"))
print("PASS" if not bad else f"FAILED {bad}", D)
sys.exit(bool(bad))
