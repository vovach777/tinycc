"""What a program with threads does on Windows, as far as Linux can play it: no poll, no
setitimer, no pidfd.  windows.py module.py [answer]: the answer is typed at a terminal."""
import io
import os
import runpy
import select
import signal
import sys

from libpy import tasks


class Sys:
    platform = "win32"

    def __getattr__(self, n):
        return getattr(sys, n)


class Terminal(io.TextIOWrapper):
    def isatty(self):
        return True


tasks._sys = Sys()
del select.poll, signal.setitimer, signal.SIGVTALRM, os.pidfd_open
if len(sys.argv) > 2:
    sys.stdin = Terminal(io.BytesIO(sys.argv[2].encode() + b"\n"))
sys.argv = sys.argv[1:2]
runpy.run_path(sys.argv[0], run_name="__main__")
