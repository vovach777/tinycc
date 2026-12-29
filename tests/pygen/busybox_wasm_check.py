#!/usr/bin/env python3
"""Compare busybox built for wasm (run by tools/wasmhost.js in node) with a
native busybox on applets that need no fork.

Usage: busybox_wasm_check.py --native build/busybox.native \
           --node tools/node --host tinycc/tools/wasmhost.js \
           --wasm /path/to/busybox.wasm
"""
import argparse, os, shutil, subprocess, sys, tempfile

def make_fixture(d):
    os.makedirs(os.path.join(d, "sub"))
    os.makedirs(os.path.join(d, "empty"))
    with open(os.path.join(d, "a.txt"), "w") as f:
        f.write("hello world\nfoo bar\nbaz qux\n")
    with open(os.path.join(d, "b.txt"), "w") as f:
        f.write("".join(f"line {i} abc {i*i}\n" for i in range(1, 30)))
    with open(os.path.join(d, "sub", "c.txt"), "w") as f:
        f.write("xyz\n")
    with open(os.path.join(d, "nums.txt"), "w") as f:
        f.write("3\n1\n10\n2\n1\n")
    with open(os.path.join(d, "dup.txt"), "w") as f:
        f.write("a\na\nb\nb\nb\nc\n")
    with open(os.path.join(d, "bin.dat"), "wb") as f:
        f.write(bytes(range(256)) * 2)
    with open(os.path.join(d, "n"), "w") as f:
        f.write("".join(f"{i}\n" for i in range(1, 5001)))
    with open(os.path.join(d, "big.txt"), "w") as f:
        f.write("".join(f"line {i} abc {i*i}\n" for i in range(1, 5001)))
    with open(os.path.join(d, "long.txt"), "w") as f:
        f.write(("0123456789abcdefghijklmnopqrstuvwxyz" * 600) + "\n")
    with open(os.path.join(d, "utf8.txt"), "w", encoding="utf-8") as f:
        f.write("привет мир\n日本語テスト\nmixed ascii\n")
    with open(os.path.join(d, "empty.txt"), "w") as f:
        pass
    os.symlink("a.txt", os.path.join(d, "link.txt"))

def cases(d):
    return [
        (["ls", d], b""), (["ls", "-l", d], b""), (["ls", "-a", d], b""),
        (["ls", "-R", d], b""),
        (["cat", d + "/a.txt"], b""), (["cat", "-n", d + "/a.txt"], b""),
        (["cat"], b"abc\ndef\n"),
        (["sed", "-n", "2p", d + "/b.txt"], b""),
        (["sed", "s/abc/ABC/g", d + "/b.txt"], b""),
        (["sed", "-e", "s/line/L/", "-e", "s/abc/X/", d + "/b.txt"], b""),
        (["grep", "-n", "abc", d + "/b.txt"], b""),
        (["grep", "-E", "a(bc|c)", d + "/a.txt"], b""),
        (["grep", "-c", "abc", d + "/b.txt"], b""),
        (["grep", "-v", "abc", d + "/a.txt"], b""),
        (["awk", "{print NR, $1, $3*2}", d + "/b.txt"], b""),
        (["awk", "{s+=$3} END {print s}", d + "/b.txt"], b""),
        (["awk", "/abc/ {print $1}", d + "/b.txt"], b""),
        (["sort", "-n", d + "/nums.txt"], b""),
        (["sort", "-u", d + "/nums.txt"], b""),
        (["sort", "-r", d + "/nums.txt"], b""),
        (["uniq", d + "/dup.txt"], b""), (["uniq", "-c", d + "/dup.txt"], b""),
        (["md5sum", d + "/a.txt", d + "/b.txt"], b""),
        (["sha1sum", d + "/a.txt"], b""), (["sha256sum", d + "/a.txt"], b""),
        (["sha512sum", d + "/a.txt"], b""), (["cksum", d + "/a.txt"], b""),
        (["wc", "-l", "-w", "-c", d + "/b.txt"], b""), (["wc"], b"a b\nc\n"),
        (["head", "-n", "3", d + "/b.txt"], b""),
        (["head", "-c", "10", d + "/a.txt"], b""),
        (["tail", "-n", "3", d + "/b.txt"], b""),
        (["tail", "-c", "10", d + "/a.txt"], b""),
        (["cut", "-d", " ", "-f", "1,3", d + "/a.txt"], b""),
        (["cut", "-c", "1-5", d + "/a.txt"], b""),
        (["tr", "a-z", "A-Z"], b"hello world\n"),
        (["rev", d + "/a.txt"], b""), (["tac", d + "/a.txt"], b""),
        (["base64", d + "/a.txt"], b""),
        (["find", d, "-type", "f"], b""),
        (["find", d, "-name", "*.txt"], b""),
        (["diff", d + "/a.txt", d + "/sub/c.txt"], b""),
        (["diff", "-u", d + "/a.txt", d + "/sub/c.txt"], b""),
        (["cmp", d + "/a.txt", d + "/a.txt"], b""),
        (["printf", "%s-%d\\n", "abc", "42"], b""),
        (["seq", "1", "5"], b""), (["seq", "5", "-2", "1"], b""),
        (["expr", "3", "+", "4"], b""),
        (["basename", "/a/b/c.txt"], b""), (["dirname", "/a/b/c.txt"], b""),
        (["pwd"], b""), (["echo", "hello", "world"], b""),
        (["true"], b""), (["false"], b""),
        (["test", "-f", d + "/a.txt"], b""), (["test", "-d", d + "/sub"], b""),
        (["cat", d + "/link.txt"], b""), (["readlink", d + "/link.txt"], b""),
        (["realpath", d + "/link.txt"], b""),
        (["xxd", d + "/a.txt"], b""), (["hexdump", "-C", d + "/a.txt"], b""),
        (["od", "-An", "-tx1", "-N16", d + "/bin.dat"], b""),
        (["strings", d + "/bin.dat"], b""),
        (["md5sum"], b"abc\n"), (["fold", "-w", "10", d + "/a.txt"], b""),
        (["nl", d + "/a.txt"], b""),
        (["paste", "-d", ",", d + "/a.txt", d + "/sub/c.txt"], b""),
        (["comm", d + "/a.txt", d + "/a.txt"], b""),
        (["tar", "-cf", "-", "-C", d, "a.txt"], b""),
        (["gzip", "-c", d + "/a.txt"], b""),
        (["touch", d + "/newfile"], b""),
        (["mkdir", "-p", d + "/newdir/x"], b""),
        (["cp", d + "/a.txt", d + "/cp.txt"], b""),
        (["mv", d + "/a.txt", d + "/mv.txt"], b""),
        (["rm", "-f", d + "/b.txt"], b""),
        (["rmdir", d + "/empty"], b""),
        (["chmod", "600", d + "/a.txt"], b""),
        (["stat", "-c", "%s %f %u %g %h", d + "/a.txt"], b""),
        (["du", d], b""), (["env"], b""), (["which", "ls"], b""),
        (["bc"], b"2+3\nsqrt(9)\n"),
        # larger inputs: 5000-line files
        (["sort", "-rn", "-k1.2", d + "/n"], b""),
        (["sort", "-n", d + "/n"], b""),
        (["sort", "-rn", d + "/n"], b""),
        (["awk", "{a[$1%7]+=$1}END{for(i=0;i<7;i++)print i,a[i]}", d + "/n"], b""),
        (["sed", "-E", "s/([0-9])([0-9])/\\2\\1/g;5,10d;$!N;P;D", d + "/n"], b""),
        (["grep", "-c", "abc", d + "/big.txt"], b""),
        (["grep", "-n", "5000", d + "/big.txt"], b""),
        (["sed", "s/abc/XYZ/g", d + "/big.txt"], b""),
        (["wc", "-l", "-w", "-c", d + "/big.txt"], b""),
        (["md5sum", d + "/big.txt"], b""),
        (["sha256sum", d + "/big.txt"], b""),
        # a 21600-character line
        (["head", "-n", "2", d + "/long.txt"], b""),
        (["tail", "-n", "1", d + "/long.txt"], b""),
        (["cut", "-c", "1-40", d + "/long.txt"], b""),
        (["fold", "-w", "72", d + "/long.txt"], b""),
        (["tr", "-d", "\\n", d + "/long.txt"], b""),
        (["wc", "-c", d + "/long.txt"], b""),
        (["md5sum", d + "/long.txt"], b""),
        # an empty file
        (["cat", d + "/empty.txt"], b""),
        (["grep", ".", d + "/empty.txt"], b""),
        (["wc", "-l", "-w", "-c", d + "/empty.txt"], b""),
        (["sort", d + "/empty.txt"], b""),
        (["uniq", d + "/empty.txt"], b""),
        (["head", "-n", "1", d + "/empty.txt"], b""),
        (["tail", "-n", "1", d + "/empty.txt"], b""),
        (["md5sum", d + "/empty.txt"], b""),
        (["sed", "-n", "1p", d + "/empty.txt"], b""),
        # UTF-8
        (["grep", "\u043f\u0440\u0438\u0432\u0435\u0442", d + "/utf8.txt"], b""),
        (["grep", "-c", "\u30c6\u30b9\u30c8", d + "/utf8.txt"], b""),
        (["sed", "s/\u043f\u0440\u0438\u0432\u0435\u0442/\u041f\u0420\u0418\u0412\u0415\u0422/", d + "/utf8.txt"], b""),
        (["wc", "-c", d + "/utf8.txt"], b""),
        (["md5sum", d + "/utf8.txt"], b""),
        # applets from the extra list
        (["date", "-u", "-d", "@1700000000", "+%Y-%m-%d %H:%M:%S %j %a"], b""),
        (["date", "-u", "-d", "@0", "+%s %Y"], b""),
        (["cal", "2", "2028"], b""),
        (["printf", "%05.1f|%-6s|%x\\n", "3.14159", "ab", "255"], b""),
        (["dc", "-e", "2 200 ^ p"], b""),
        (["factor", "1234567890123"], b""),
        (["expr", "length", "hello"], b""),
        (["sha3sum", d + "/a.txt"], b""),
        (["gzip", "-9", "-c", d + "/a.txt"], b""),
        (["bzip2", "-c", d + "/a.txt"], b""),
        (["unzip", "-l", d + "/no-such.zip"], b""),
    ]

def norm(name, out):
    # node's fs.readdirSync returns names alphabetically; Linux getdents order
    # differs.  The set of entries is the same.
    if name in ("find", "env"):
        return b"\n".join(sorted(out.splitlines())) + b"\n"
    return out

def run_case(args_fn, inp, native, node, host, wasm):
    d = tempfile.mkdtemp(prefix="bbwasm_")
    try:
        make_fixture(d)
        args = args_fn(d)
        pn = subprocess.run([native] + args, input=inp, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, timeout=30)
        # the wasm run gets its own fixture so stateful applets cannot interfere
        d2 = tempfile.mkdtemp(prefix="bbwasm_")
        try:
            make_fixture(d2)
            args2 = args_fn(d2)
            # paths embedded in output should be comparable: replace d by d2
            pw = subprocess.run([node, host, wasm] + args2, input=inp,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 timeout=120)
            outn = pn.stdout.replace(d.encode(), b"@DIR@")
            outw = pw.stdout.replace(d2.encode(), b"@DIR@")
            errn = pn.stderr.replace(d.encode(), b"@DIR@")
            errw = pw.stderr.replace(d2.encode(), b"@DIR@")
            ok = (pn.returncode == pw.returncode and norm(args[0], outn) == norm(args2[0], outw))
            return ok, pn.returncode, pw.returncode, outn, outw, errn, errw
        finally:
            shutil.rmtree(d2)
    finally:
        shutil.rmtree(d)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--native", required=True)
    ap.add_argument("--node", required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--wasm", required=True)
    a = ap.parse_args()
    # The cases are written against a concrete directory; use factories.
    templates = None
    tmp = tempfile.mkdtemp(prefix="bbwasm_t_")
    make_fixture(tmp)
    raw = cases(tmp)
    shutil.rmtree(tmp)
    total = bad = 0
    for args, inp in raw:
        # turn the template path into a per-case factory
        def factory(d, args=args, tmp=tmp):
            return [x.replace(tmp, d) if isinstance(x, str) else x for x in args]
        ok, rn, rw, outn, outw, errn, errw = run_case(factory, inp, a.native, a.node, a.host, a.wasm)
        total += 1
        if not ok:
            bad += 1
            print("DIFF", factory("@DIR@"), "rc", rn, rw)
            print("  native out", outn[:300])
            print("  wasm   out", outw[:300])
            print("  native err", errn[:300])
            print("  wasm   err", errw[:300])
    print(f"busybox applets: {total - bad}/{total} match native (stdout and exit code)")
    return 1 if bad else 0

if __name__ == "__main__":
    sys.exit(main())
