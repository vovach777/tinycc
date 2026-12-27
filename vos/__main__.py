"""An operating system inside one Python: a shell, files, pipes, programs in C made into Python.
Nothing of the host is started.  CPython 3.13, the standard library only.

    python3 vos.pyz 'ls -la | wc -l'            a command; files stay in ./vos.tar
    python3 vos.pyz -s work.tar 'make'          another session
    python3 vos.pyz -n 'echo hi'                nothing is kept
    python3 vos.pyz --put photo.jpg --get out.bmp 'ffmpeg -i photo.jpg out.bmp'
    python3 vos.pyz --get out.bmp=results/      into another folder, or under another name
    python3 vos.pyz                             commands line by line
    python3 vos.pyz --list                      the packages

Packages (*.vpk) are looked for beside vos.pyz.  The exit code is that of the command."""
import argparse, os, sys


def main():
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13):
        print(f"vos: needs CPython 3.13, this is {sys.implementation.name} {sys.version.split()[0]}", file=sys.stderr)
        return 125
    a = argparse.ArgumentParser(prog="vos.pyz", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("command", nargs="?")
    a.add_argument("-s", "--session", default="vos.tar", metavar="FILE")
    a.add_argument("-n", "--nothing-kept", action="store_true")
    a.add_argument("-i", "--stdin", action="store_true", help="give the command the standard input")
    a.add_argument("--put", action="append", default=[], metavar="FILE[=PATH]", help="copy a file of the host in, before the command")
    a.add_argument("--get", action="append", default=[], metavar="PATH[=FILE]", help="copy a file out, after the command: into the current folder, or where it is said")
    a.add_argument("--list", action="store_true")
    o = a.parse_args()
    import vos
    out, err = sys.stdout.buffer, sys.stderr.buffer
    try:
        if o.list:
            vos.boot()
            for p in vos.packages.values():
                print(f"{p['name']:10} {p['version']:10} {p['about']}")
            return 0
        s = vos.Session(None if o.nothing_kept else o.session)
        for f in o.put:
            f, _, to = (f, "", "") if os.path.exists(f) else f.partition("=")
            with open(f, "rb") as h:
                s.write(to + os.path.basename(f) if to.endswith("/") else to or os.path.basename(f), h.read())

        def one(c, data=b""):
            r = s.run(c, data)
            out.write(r.out); out.flush()
            err.write(r.err); err.flush()
            return r.code
        code = 0
        if o.command is not None:
            code = one(o.command, sys.stdin.buffer.read() if o.stdin else b"")
        elif not o.put and not o.get:
            tty = sys.stdin.isatty()
            while True:
                if tty:
                    print(f"{s.cwd} $ ", end="", flush=True)
                c = sys.stdin.readline()
                if not c or c.strip() == "exit":
                    break
                code = one(c)
        for f in o.get:
            f, _, to = f.partition("=")
            to = to or os.path.basename(f)
            if to.endswith("/") or os.path.isdir(to):
                to = os.path.join(to, os.path.basename(f))
            data = s.read(f)
            with open(to, "wb") as h:
                h.write(data)
            print(f"vos: {f} -> {os.path.abspath(to)}, {len(data)} bytes", file=sys.stderr)
        return code
    except (vos.Error, OSError) as e:
        print(f"vos: {e}", file=sys.stderr)
        return 125


if __name__ == "__main__":
    sys.exit(main())
