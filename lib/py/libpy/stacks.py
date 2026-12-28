"""Stacks of Python functions that can be left and gone on with: ordinary functions instead of
generators for the tasks (pymat.py -fstacks).  CPython 3.12 to 3.14 of 64 bits with ctypes.

A call from Python to Python does not use the stack of C: the frames lie in memory of the
interpreter, and `return` reads the frame to go on with from the frame that ends.  `_jump` writes
another one there, so its return leads into another stack.  Each stack has frames in a chunk of
its own, its depth of recursion and the exception it is handling.

Between a stack and who switches to it there must be no call out of C (sorted, a signal
handler, a class): that has an interpreter loop of its own.  tasks._nested keeps track of it.

`probe` looks whether this Python is laid out as expected before anything is written."""
import sys

# in PyThreadState: current_frame, py_recursion_remaining, py_recursion_limit, exc_info
# 3.12 has `cframe` in place of the first: the address of where current_frame is, another one in
# each interpreter loop.  So `_at` is where the address of current_frame is found; from 3.13 on
# it never changes and lies in `_cell`.
LAYOUT = {(3, 12): (56, 28, 32, 104), (3, 13): (72, 44, 48, 120), (3, 14): (72, 48, 52, 120)}
FRAME, DEPTH, LIMIT, EXC = LAYOUT.get(sys.version_info[:2], (0,) * 4)
Q = I = _chunk = _top = _end = _at = _cell = _depth = _exc = _full = None


class Stack:
    __slots__ = ("frame", "chunk", "top", "end", "depth", "exc", "fn", "done", "result")

    def __init__(self, fn=None):
        self.fn, self.done, self.result, self.frame = fn, False, None, 0


current = home = Stack()                        # who runs; where an ended stack leads
_free: list = []


def probe():
    """None, or why this Python is not fit.  Only reads."""
    global Q, I, _chunk, _top, _end, _at, _cell, _depth, _exc
    if sys.implementation.name != "cpython" or sys.version_info[:2] not in LAYOUT:
        return f"needs CPython 3.12, 3.13 or 3.14, this is {sys.implementation.name} {sys.version.split()[0]}"
    if sys.maxsize < 2 ** 32:
        return "needs a 64-bit Python"
    if hasattr(sys, "gettotalrefcount"):
        return "a debug build of Python"
    try:
        import ctypes
        import sysconfig
        if sysconfig.get_config_var("Py_GIL_DISABLED"):
            return "a build of Python without the GIL"
        get = ctypes.pythonapi.PyThreadState_Get
        get.restype, get.argtypes = ctypes.c_size_t, []
        ts = get()
        Q = memoryview((ctypes.c_char * (1 << 47)).from_address(0)).cast("B").cast("Q")
        I = Q.cast("B").cast("i")
    except Exception as e:
        return f"no ctypes: {type(e).__name__}: {e}"
    if I[ts + LIMIT >> 2] != sys.getrecursionlimit() or not 0 < I[ts + DEPTH >> 2] <= I[ts + LIMIT >> 2]:
        return "PyThreadState is laid out differently (recursion)"
    if sys.version_info >= (3, 13):
        _cell = ctypes.c_uint64(ts + FRAME)
        _at = ctypes.addressof(_cell) >> 3
    else:
        _at = ts + FRAME >> 3
    f = Q[Q[_at] >> 3]
    for at in range(ts + 200, ts + 264, 8):     # Windows has a shorter `long` before them
        chunk, top, end = Q[at >> 3], Q[at + 8 >> 3], Q[at + 16 >> 3]
        if chunk < f < top <= end and end - chunk < 1 << 30 and not end - chunk & 4095:
            break
    else:
        return "PyThreadState is laid out differently (stack of frames)"
    if Q[f >> 3] != id(probe.__code__) or Q[(f >> 3) + 2] != id(probe):
        return "a frame is laid out differently"
    if not ts < Q[ts + EXC >> 3] < ts + 4096 and not sys.exc_info()[0]:
        e = Q[ts + EXC >> 3]                    # inside of a generator: in the generator
        if e & 7 or not e:
            return "PyThreadState is laid out differently (exceptions)"
    _depth, _exc = ts + DEPTH >> 2, ts + EXC >> 3
    _chunk, _top, _end = at >> 3, (at >> 3) + 1, (at >> 3) + 2
    return None


def begin():
    """Who calls this is where the stacks come back to."""
    global home, _full
    home, _full = current, I[_depth]


def _jump(frame):
    Q[(Q[Q[_at] >> 3] >> 3) + 1] = frame             # frame.previous: where `return` leads


def switch(to):
    """Leave the current stack here and go on with another, where it was left."""
    global current
    me = current
    me.frame, me.chunk, me.top, me.end, me.depth = \
        Q[Q[_at] >> 3], Q[_chunk], Q[_top], Q[_end], I[_depth]
    e = Q[_exc] >> 3
    me.exc, Q[e] = Q[e], to.exc if to.frame else 0
    current = to
    if to.frame:
        _jump(to.frame)
    else:
        Q[_chunk], Q[_top], Q[_end] = _free.pop() if _free else (0, 0, 0)
        I[_depth] = _full
        _run(to)
    # by now `me` is another one: who is being gone on with, in its own frame
    Q[_chunk], Q[_top], Q[_end], I[_depth] = me.chunk, me.top, me.end, me.depth


def _run(me):
    global current
    Q[(Q[Q[_at] >> 3] >> 3) + 1] = 0                 # the bottom: who walks the frames ends here
    try:
        me.result = me.fn()
    except BaseException as e:
        me.result = e
    me.done, me.fn = True, None
    current = to = home
    f = Q[Q[_at] >> 3]
    _free.append((Q[_chunk], f, Q[_end]))
    Q[Q[_exc] >> 3] = to.exc
    Q[(f >> 3) + 1] = to.frame
