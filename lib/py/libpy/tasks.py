"""C11 <threads.h> of LibPy: tasks of one OS thread, each a Python generator.

tools/pytask.py makes a generator of every function that may run long or wait: `if _T: yield`
at its entry and in its loops, `yield from` at its calls.  A task is such a generator with a
stack of its own; `run` below resumes one after another.  A yield is either a point where the
time was up (`_T`) or the end of a wait's preparation (`task.waits` says for what).

Between two points nothing else runs, so everything here is written without locks.

Time: a tick of the process's CPU time (SIGVTALRM) raises `_T`, looked at in the points.  With
PYGEN_SEED=n in the environment, or without such a signal, `_T` is always up and the quantum
is a number of points; with a seed that number and the next task are random, the same for the
same seed.

What C calls undefined stops the program: a mutex that was not initialised, unlocked by
another task, locked again by its owner, destroyed while locked; a join of a task joined or
detached; tasks that all wait for each other.
"""

from __future__ import annotations

import os as _os
import random as _random
import signal as _signal
import time as _time
from collections import deque as _deque

from .abi import cfunc, cgen

QUANTUM = 0.01                      # seconds of CPU time
POINTS = 2000                       # the same without a clock
STACK = 16384
NS = 1000000000

_mem = _heap = _lc = _FN = None
_g = None                           # globals of the program's module
_raw: dict = {}                     # address -> function, generators as they are
_cur = None
_ready: _deque = _deque()
_sleep: list = []
_tasks: dict = {}                   # id -> Task, until joined or, detached, finished
_mtx: dict = {}
_cnd: dict = {}
_once: dict = {}
_tss: dict = {}
_ids = 0
_rng = None
_count = False                      # the quantum is a number of points


def bind(mem, heap, lc, fn):
    global _mem, _heap, _lc, _FN
    _mem, _heap, _lc, _FN = mem, heap, lc, fn


def _trap(text):
    raise SystemExit(f"pygen: {text}")


class _ThreadExit(Exception):
    def __init__(self, status):
        self.status = status


class Task:
    __slots__ = ("id", "name", "gen", "sp", "sl", "block", "errno", "waits", "wake", "timedout",
                 "done", "result", "joiner", "detached", "tss")

    def __init__(self, name, gen):
        global _ids
        _ids += 1
        self.id, self.name, self.gen = _ids, name, gen
        self.block = self.errno = self.result = 0
        self.waits = self.wake = self.joiner = None
        self.timedout = self.done = self.detached = False
        self.tss = {}


# ---------------------------------------------------------------- functions by address

def _is_gen(f):
    return bool(getattr(f, "__code__", None) and f.__code__.co_flags & 0x20)


def _through(f):
    """f, a generator, for a caller that cannot wait (LibPy's qsort, a signal, atexit): runs
    to its end; the other tasks stand still meanwhile."""
    def call(*args):
        up, _g["_T"] = _g["_T"], False
        it = f(*args)
        try:
            while True:
                next(it)
                if _cur.waits:
                    _trap(f"{f.__name__} waits for {_cur.waits} inside a call from the C library")
        except StopIteration as e:
            return e.value
        finally:
            _g["_T"] = _g["_T"] or up
    call.__name__ = f.__name__
    return call


def _wrapped(f):
    def gen(*args):
        return f(*args)
        yield
    gen.__name__ = f.__name__
    return gen


class _Gens(dict):
    """address -> generator function, for calls through pointers."""
    def __missing__(self, p):
        f = _raw.get(p) or _FN[p]
        self[p] = g = f if _is_gen(f) else _wrapped(f)
        return g


GN = _Gens()


def functions(table):
    """Register the program's functions: `FN` gets what anyone may call; the result is the
    table for `yield from`."""
    _raw.update(table)
    _FN.update({a: _through(f) if _is_gen(f) else f for a, f in table.items()})
    return GN


# ---------------------------------------------------------------- the scheduler

def run(g, main, args):
    """main and every task it makes; returns when main does."""
    global _g, _rng, _cur, _count
    _g = g
    seed = _os.environ.get("PYGEN_SEED")
    _rng = _random.Random(seed) if seed else None
    _count = _rng is not None or not hasattr(_signal, "setitimer")
    first = _cur = Task("main", main(*args))
    first.sp, first.sl = g["_sp"], g["_sl"]
    _tasks[first.id] = first
    t = first
    try:
        while True:
            if t is not _cur or t.gen is None:
                _cur = t
                g["_sp"], g["_sl"] = t.sp, t.sl
                _lc.set_errno_mem(t.errno)
            try:
                if _count:
                    n = _rng.choice((1, 2, 3, 5, 10, 50, 300)) if _rng else POINTS
                    g["_T"] = bool(_ready or _sleep)
                    while n:
                        next(t.gen)
                        if t.waits:
                            break
                        n -= 1
                else:
                    g["_T"] = False
                    next(t.gen)
            except StopIteration as e:
                if t is first:
                    return e.value
                _finish(t, e.value or 0)
            except _ThreadExit as e:
                _finish(t, e.status)
            else:
                t.sp, t.sl, t.errno = g["_sp"], g["_sl"], _errno()
                if not t.waits:
                    _ready.append(t)
            t = _next()
            if t is None:                       # main left by thrd_exit, the others are done
                return 0
    finally:
        _tick(False)
        for t in list(_tasks.values()):
            t.gen.close()


def _errno():
    return int.from_bytes(_mem.read_bytes(_lc.errno_location(), 4), "little")


def _next():
    while True:
        if _sleep:
            now = _time.time()
            for t in [t for t in _sleep if t.wake <= now]:
                t.timedout = True
                _wake(t)
        if _ready:
            if _rng and len(_ready) > 1:
                k = _rng.randrange(len(_ready))
                t = _ready[k]
                del _ready[k]
                return t
            return _ready.popleft()
        if _sleep:
            _time.sleep(max(0, min(t.wake for t in _sleep) - _time.time()))
            continue
        left = [t for t in _tasks.values() if not t.done]
        if not left:
            return None
        _trap("deadlock: " + "; ".join(f"{t.name} waits for {t.waits}" for t in left))


def _wake(t):
    t.waits = None
    if t.wake is not None:
        t.wake = None
        _sleep.remove(t)
    _ready.append(t)


def _wait(what, until=None):
    """The current task stops here until _wake(it); False when `until` came first."""
    t = _cur
    t.waits, t.timedout = what, False
    if until is not None:
        t.wake = until
        _sleep.append(t)
    yield
    return not t.timedout


def _finish(t, status):
    for _ in range(4):                          # TSS_DTOR_ITERATIONS
        vals, t.tss = t.tss, {}
        for key, v in vals.items():
            if v and _tss.get(key):
                _FN[_tss[key]](v)
    if t.block:
        _heap.free(t.block)
    t.done, t.result = True, status
    if t.joiner:
        _wake(t.joiner)
    if t.detached:
        del _tasks[t.id]
    if sum(not x.done for x in _tasks.values()) < 2:
        _tick(False)


_ticking = False


def _up(sig, frame):
    _g["_T"] = True


def _tick(on):
    global _ticking
    if _count:
        _g["_T"] = on
    elif on != _ticking:
        if on:
            _signal.signal(_signal.SIGVTALRM, _up)
        _signal.setitimer(_signal.ITIMER_VIRTUAL, on and QUANTUM, on and QUANTUM)
        _ticking = on
        if not on:
            _g["_T"] = False


# ---------------------------------------------------------------- thrd

@cfunc
def thrd_create(thr, func, arg):
    b = _heap.malloc(STACK + 16)
    if not b:
        return 3
    f = GN[func]
    t = Task("", f(arg))
    t.name = f"task {t.id} ({f.__name__})"
    t.block, t.sl = b, b + 15 & -16
    t.sp = t.sl + STACK
    _tasks[t.id] = t
    _mem.write_bytes(thr, t.id.to_bytes(8, "little"))
    _ready.append(t)
    _tick(True)
    return 0


@cfunc
def thrd_equal(a, b):
    return int(a == b)


@cfunc
def thrd_current():
    return _cur.id


@cgen
def thrd_yield():
    t = _cur
    _ready.append(t)
    t.waits = "its turn"
    yield
    t.waits = None


@cgen
def thrd_sleep(duration, remaining):
    yield from _wait("the clock", _time.time() + _timespec(duration))
    if remaining:
        _mem.write_bytes(remaining, bytes(16))
    return 0


@cgen
def thrd_exit(res):
    raise _ThreadExit(res)
    yield


def _task(thr, what):
    t = _tasks.get(thr)
    if t is None or t.detached:
        _trap(f"{what}: task {thr} was joined, detached or never made")
    return t


@cfunc
def thrd_detach(thr):
    t = _task(thr, "thrd_detach")
    t.detached = True
    if t.done:
        del _tasks[thr]
    return 0


@cgen
def thrd_join(thr, res):
    t = _task(thr, "thrd_join")
    if t.joiner:
        _trap(f"thrd_join: two tasks join {t.name}")
    if not t.done:
        t.joiner = _cur
        yield from _wait(f"the end of {t.name}")
    del _tasks[thr]
    if res:
        _mem.write_bytes(res, (t.result & 0xFFFFFFFF).to_bytes(4, "little"))
    return 0


def _timespec(p):
    s, ns = (int.from_bytes(_mem.read_bytes(p + k, 8), "little", signed=True) for k in (0, 8))
    return s + ns / NS


# ---------------------------------------------------------------- mtx

class _Mutex:
    __slots__ = "recursive", "timed", "owner", "count", "queue"

    def __init__(self, kind):
        self.recursive, self.timed = bool(kind & 1), bool(kind & 2)
        self.owner, self.count, self.queue = None, 0, _deque()


def _mutex(m, what):
    x = _mtx.get(m)
    if x is None:
        _trap(f"{what}: no mutex at {m:#x} (mtx_init was not called, or mtx_destroy was)")
    return x


@cfunc
def mtx_init(m, kind):
    _mtx[m] = _Mutex(kind)
    return 0


def _again(m, x):
    if not x.recursive:
        _trap(f"mtx_lock: {_cur.name} already holds the mutex at {m:#x}")
    x.count += 1
    return 0


@cgen
def mtx_lock(m):
    x = _mtx.get(m) or _mutex(m, "mtx_lock")
    if x.owner is _cur:
        return _again(m, x)
    while x.owner:
        x.queue.append(_cur)
        yield from _wait(f"the mutex at {m:#x} held by {x.owner.name}")
    x.owner = _cur
    return 0


@cgen
def mtx_timedlock(m, t):
    x = _mutex(m, "mtx_timedlock")
    if not x.timed:
        _trap(f"mtx_timedlock: the mutex at {m:#x} is not mtx_timed")
    if x.owner is _cur:
        return _again(m, x)
    until = _timespec(t)
    while x.owner:
        x.queue.append(_cur)
        if not (yield from _wait(f"the mutex at {m:#x} held by {x.owner.name}", until)):
            if _cur in x.queue:
                x.queue.remove(_cur)
            return 4
    x.owner = _cur
    return 0


@cfunc
def mtx_trylock(m):
    x = _mutex(m, "mtx_trylock")
    if x.owner is None:
        x.owner = _cur
        return 0
    if x.owner is _cur and x.recursive:
        x.count += 1
        return 0
    return 1


@cfunc
def mtx_unlock(m):
    x = _mtx.get(m) or _mutex(m, "mtx_unlock")
    if x.owner is not _cur:
        _trap(f"mtx_unlock: {_cur.name} does not hold the mutex at {m:#x}")
    if x.count:
        x.count -= 1
        return 0
    x.owner = None
    if x.queue:
        _wake(x.queue.popleft())
    return 0


@cfunc
def mtx_destroy(m):
    x = _mutex(m, "mtx_destroy")
    if x.owner:
        _trap(f"mtx_destroy: the mutex at {m:#x} is held by {x.owner.name}")
    del _mtx[m]


# ---------------------------------------------------------------- cnd

def _cond(c, what):
    q = _cnd.get(c)
    if q is None:
        _trap(f"{what}: no condition variable at {c:#x} (cnd_init was not called)")
    return q


@cfunc
def cnd_init(c):
    _cnd[c] = _deque()
    return 0


@cfunc
def cnd_signal(c):
    q = _cond(c, "cnd_signal")
    if q:
        _wake(q.popleft())
    return 0


@cfunc
def cnd_broadcast(c):
    q = _cond(c, "cnd_broadcast")
    while q:
        _wake(q.popleft())
    return 0


def _cnd_wait(c, m, until, what):
    q = _cond(c, what)
    q.append(_cur)
    mtx_unlock(m)
    ok = yield from _wait(f"the condition variable at {c:#x}", until)
    if not ok and _cur in q:
        q.remove(_cur)
    yield from mtx_lock(m)
    return 0 if ok else 4


@cgen
def cnd_wait(c, m):
    return (yield from _cnd_wait(c, m, None, "cnd_wait"))


@cgen
def cnd_timedwait(c, m, t):
    return (yield from _cnd_wait(c, m, _timespec(t), "cnd_timedwait"))


@cfunc
def cnd_destroy(c):
    if _cond(c, "cnd_destroy"):
        _trap(f"cnd_destroy: tasks wait for the condition variable at {c:#x}")
    del _cnd[c]


# ---------------------------------------------------------------- once, tss

@cgen
def call_once(flag, func):
    q = _once.get(flag)
    if q is None:
        q = _once[flag] = _deque()
        yield from GN[func]()
        _once[flag] = 1
        while q:
            _wake(q.popleft())
    elif q != 1:
        q.append(_cur)
        yield from _wait(f"call_once at {flag:#x}")


@cfunc
def tss_create(key, dtor):
    k = len(_tss) + 1
    _tss[k] = dtor
    _mem.write_bytes(key, k.to_bytes(4, "little"))
    return 0


@cfunc
def tss_get(key):
    return _cur.tss.get(key, 0)


@cfunc
def tss_set(key, val):
    _cur.tss[key] = val
    return 0


@cfunc
def tss_delete(key):
    _tss[key] = 0
