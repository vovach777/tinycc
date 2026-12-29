#!/usr/bin/env python3
"""Check ffmpeg built for wasm (wasmhost.js in node) against pymat's
build/ffmpeg.py: PPM -> BMP, scaled and unscaled, must be byte identical.

Usage: ffmpeg_wasm_check.py --node tools/node --host tinycc/tools/wasmhost.js \
          --wasm /path/to/ffmpeg.wasm --ffmpeg-py build/ffmpeg.py \
          --libpy tinycc/lib/py
"""
import argparse, os, shutil, subprocess, sys, tempfile

def make_ppm(path, w=16, h=12):
    with open(path, "wb") as f:
        f.write(b"P6\n%d %d\n255\n" % (w, h))
        for y in range(h):
            for x in range(w):
                f.write(bytes([(x * 17) % 256, (y * 21) % 256, (x * 7 + y * 11) % 256]))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--wasm", required=True)
    ap.add_argument("--ffmpeg-py", required=True)
    ap.add_argument("--libpy", required=True)
    a = ap.parse_args()
    a.node = os.path.abspath(a.node)
    a.host = os.path.abspath(a.host)
    a.wasm = os.path.abspath(a.wasm)
    a.ffmpeg_py = os.path.abspath(a.ffmpeg_py)
    a.libpy = os.path.abspath(a.libpy)
    d = tempfile.mkdtemp(prefix="ffwasm_")
    bad = total = 0
    try:
        ppm = os.path.join(d, "in.ppm")
        make_ppm(ppm)
        cases = [
            ["-y", "-i", "in.ppm", "-vf", "scale=8:8", "out.bmp"],
            ["-y", "-i", "in.ppm", "out.bmp"],
        ]
        for args in cases:
            total += 1
            wout = os.path.join(d, "w.bmp")
            pout = os.path.join(d, "p.bmp")
            for p in (wout, pout):
                if os.path.exists(p): os.unlink(p)
            wasm_args = [x if x != "out.bmp" else "w.bmp" for x in args]
            py_args = [x if x != "out.bmp" else "p.bmp" for x in args]
            pw = subprocess.run([a.node, a.host, a.wasm] + wasm_args, cwd=d,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            env = dict(os.environ, PYTHONPATH=a.libpy)
            pp = subprocess.run([sys.executable, a.ffmpeg_py] + py_args, cwd=d,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env=env, timeout=300)
            wb = open(wout, "rb").read() if os.path.exists(wout) else None
            pb = open(pout, "rb").read() if os.path.exists(pout) else None
            ok = pw.returncode == pp.returncode and wb is not None and wb == pb
            print(("OK  " if ok else "DIFF"), " ".join(args),
                  f"wasm_rc={pw.returncode} py_rc={pp.returncode}",
                  f"wasm_bytes={len(wb) if wb is not None else None}",
                  f"py_bytes={len(pb) if pb is not None else None}")
            if not ok:
                bad += 1
                print("  wasm err:", pw.stderr[-500:])
                print("  py err:", pp.stderr[-500:])
        print(f"ffmpeg ppm->bmp: {total - bad}/{total} byte-identical to build/ffmpeg.py")
    finally:
        shutil.rmtree(d)
    return 1 if bad else 0

if __name__ == "__main__":
    sys.exit(main())
