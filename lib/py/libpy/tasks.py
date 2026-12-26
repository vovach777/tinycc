"""C11 <threads.h> of LibPy: tasks of one OS thread, each a Python generator.  <pthread.h>
stands on the same tasks, in posix.py.

tools/pytask.py makes a generator of every function that may run long or wait: `if _T: yield`
at its entry and in its loops, `yield from` at its calls.  A task is such a generator with a
stack of its own; `run` below resumes one after another.  A yield is either a point where the
time was up (`_T`) or the end of a wait's preparation (`task.waits` says for what).

Between two points nothing else runs, so everything here is written without locks.

A program that makes no tasks stays without generators; `alone` gives it these functions as
ordinary ones, for the only task it has.

The scheduler is a coroutine of asyncio, `run`; asyncio sees one coroutine and knows nothing of
the tasks.  It is there for the waits: a pipe or a terminal with nothing to read, a process
that has not ended (its pidfd becomes readable), the clock.  No other OS thread is made.  It
gets its turn every quantum, so coroutines of the program around it live on
(cabi.start_async).

A mutex or a condition variable keeps in its first 8 bytes the number under which it is known
here: memory cleared or used for something else is not taken for the old one.

Time: a tick of the process's CPU time (SIGVTALRM) raises `_T`, looked at in the points.  With
PYGEN_SEED=n in the environment, or without such a signal (also when the program does not run
in the main thread of Python), `_T` is always up and the quantum
is a number of points; with a seed that number and the next task are random, the same for the
same seed.

What C calls undefined stops the program: a mutex that was not initialised, unlocked by
another task, locked again by its owner, destroyed while locked; a join of a task joined or
detached; tasks that all wait for each other.
"""

from __future__ import annotations

import os as _os
import random as _random
import select as _select
import signal as _signal
import sys as _sys
import time as _time
from collections import deque as _deque

from .abi import cfunc, cgen

QUANTUM = 0.01                      # seconds of CPU time
POINTS = 2000                       # the same without a clock
STACK = 16384
NS = 1000000000

_mem = _heap = _lc = _FN = None
_g: dict = {"_T": False}            # globals of the program's module
_tls = (0, 0, b"")                  # start, size, first contents of the thread-local block
_raw: dict = {}                     # address -> function, generators as they are
_cur = None
_ready: _deque = _deque()
_sleep: list = []
_tasks: dict = {}                   # id -> Task, until joined or, detached, finished
_mtx: dict = {}                     # number -> Mutex
_cnd: dict = {}                     # number -> Cond
_once: dict = {}
_tss: dict = {}
_ids = 0
_rng = None
_count = False                      # the quantum is a number of points
_loop = None                        # asyncio's
_bell = None                        # a future, while the scheduler has nobody to run
_slice = 0.0                        # when asyncio had its last turn
_fds: dict = {}                     # (descriptor, for writing) -> tasks that wait for it
_nested = 0                         # calls of `alone`: nobody to switch to


def bind(mem, heap, lc, fn):
    global _mem, _heap, _lc, _FN, _cur
    _mem, _heap, _lc, _FN = mem, heap, lc, fn
    _cur = Task("main", None)
    _tasks[_cur.id] = _cur


def trap(text):
    raise SystemExit(f"pygen: {text}")


class ThreadExit(Exception):
    def __init__(self, status):
        self.status = status


class Task:
    __slots__ = ("id", "name", "gen", "sp", "sl", "tp", "block", "errno", "waits", "wake", "timedout",
                 "done", "result", "joiner", "detached", "tss", "ticket", "line")

    def __init__(self, name, gen):
        global _ids
        _ids += 1
        self.id, self.name, self.gen = _ids, name, gen
        self.tp = self.block = self.errno = self.result = 0
        self.waits = self.wake = self.joiner = self.line = None
        self.timedout = self.done = self.detached = False
        self.tss = {}


# ---------------------------------------------------------------- functions by address

def current():
    return _cur


def _is_gen(f):
    return bool(getattr(f, "__code__", None) and f.__code__.co_flags & 0x20)


def alone(f):
    """f, a generator, as an ordinary function: for a program without tasks, and for a caller
    that cannot wait (LibPy's qsort, a signal, atexit).  It runs to its end; other tasks
    stand still meanwhile."""
    fast = getattr(f, "fast", None)

    def call(*args):
        global _nested
        if fast and (r := fast(*args)) is not None:
            return r
        up, _g["_T"] = _g["_T"], False
        it = f(*args)
        _nested += 1
        try:
            while True:
                next(it)
                if _cur.waits:
                    if len(_tasks) > 1:
                        trap(f"{f.__name__} waits for {_cur.waits} inside a call from the C "
                              "library")
                    _wait_alone()
        except StopIteration as e:
            return e.value
        finally:
            _nested -= 1
            _g["_T"] = _g["_T"] or up
    call.__name__ = f.__name__
    return call


def _wait_alone():
    t = _cur
    if t.wake is not None:
        _time.sleep(max(0, t.wake - _time.time()))
        expire(t)
    elif t not in _ready:                       # not thrd_yield
        trap(f"deadlock: {t.name} waits for {t.waits}")
    _ready.clear()


class Registry(dict):
    """cabi.FN, address -> function: what anyone may call."""
    def update(self, table):
        super().update({a: alone(f) if _is_gen(f) else f for a, f in table.items()})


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
        f = getattr(f, "gen", f)                # read: read_gen
        self[p] = g = f if _is_gen(f) else _wrapped(f)
        return g


GN = _Gens()


# ---------------------------------------------------------------- stacks that switch (-fstacks)
# The program's functions are ordinary and the current stack is left where the task stops.  What
# waits in LibPy stays a generator; `waiting` runs it on the stack of the task.

_st = None                          # libpy/stacks.py, if the program was made for it


def on_stacks():
    """The first thing a module made with -fstacks calls."""
    global _st, GN
    from . import stacks
    if why := stacks.probe():
        trap(f"-fstacks: {why}")
    _st, GN = stacks, _Funcs()
    return _pause


def _step(s):
    _st.switch(s)
    if s.done:
        if isinstance(s.result, BaseException):
            raise s.result
        raise StopIteration(s.result)


def _pause():
    if _nested:                                 # called back out of C: nobody can go on
        _g["_T"] = False
    else:
        _st.switch(_st.home)


def waiting(gen, plain):
    """gen, a function of LibPy that waits, as an ordinary one for the program."""
    fast, still = getattr(plain, "fast", None), alone(gen)

    def call(*args):
        if fast and (r := fast(*args)) is not None:
            return r
        if _nested:
            return still(*args)
        it = gen(*args)
        try:
            while True:
                r = next(it)
                if r is None:
                    _st.switch(_st.home)
                else:                           # _call: a function of the program
                    r[0](*r[1])
        except StopIteration as e:
            return e.value
    call.__name__ = gen.__name__
    return call


def _call(p, *args):
    """Out of a generator of LibPy: the program's function at p."""
    if _st:
        yield GN[p], args
    else:
        yield from GN[p](*args)


def _shut(f):
    """f for a caller in C: nobody is switched to until it returns."""
    def call(*args):
        global _nested
        _nested += 1
        try:
            return f(*args)
        finally:
            _nested -= 1
    call.__name__ = f.__name__
    return call


class _Funcs(dict):
    """address -> function, for the program's calls through pointers."""
    def __missing__(self, p):
        f = _raw.get(p) or _FN[p]
        g = getattr(f, "gen", f)
        self[p] = f = waiting(g, f) if _is_gen(g) else f
        return f


def _body_now(f, arg):
    try:
        status = f(arg)
    except ThreadExit as e:
        status = e.status
    _drop_keys_now()
    return status


def _main_now(main, args):
    try:
        return main(*args)
    except ThreadExit:
        _drop_keys_now()
        raise


def _drop_keys_now():
    for f, v in _keys():
        GN[f](v)


def functions(table):
    """Register the program's functions: `FN` gets what anyone may call; the result is the
    table for `yield from`."""
    _raw.update(table)
    if _st:
        table = {a: f if f.__module__.startswith("libpy.") else _shut(f) for a, f in table.items()}
    _FN.update(table)
    return GN


# ---------------------------------------------------------------- the scheduler

def _windows():
    """There asyncio waits neither for a terminal nor for a pipe that others opened."""
    _sys.stdout.flush()
    print("pygen: warning: pthread.h on Windows: blocking I/O stops all threads", file=_sys.stderr)
    if _sys.stdin and _sys.stdin.isatty():      # else there is nobody to ask: go on
        print("continue at your own risk? [y/N] ", end="", file=_sys.stderr, flush=True)
        if _sys.stdin.readline().strip().lower() not in ("y", "yes"):
            raise SystemExit(1)


async def run(g, main, args, tls=None):
    """main and every task it makes; ends when main does.  tls: address and size of the
    thread-local block in the image, main's own."""
    global _g, _rng, _cur, _count, _tls, _loop, _slice
    if _sys.platform == "win32":
        _windows()
    import asyncio
    _loop, _slice = asyncio.get_running_loop(), _time.time()
    _g = g
    if tls:
        _tls = (*tls, _mem.read_bytes(*tls))
    seed = _os.environ.get("PYGEN_SEED")
    _rng = _random.Random(seed) if seed else None
    _count = _rng is not None or not hasattr(_signal, "setitimer")
    first = _cur
    step = _step if _st else next
    if _st:
        _st.begin()
    first.gen = _st.Stack(lambda: _main_now(main, args)) if _st else _main(main(*args))
    first.tp = _tls[0]
    first.sp, first.sl = g["_sp"], g["_sl"]
    t = first
    try:
        while True:
            if t is not _cur:
                _cur = t
                g["_sp"], g["_sl"], g["_tp"] = t.sp, t.sl, t.tp
                _lc.set_errno_mem(t.errno)
            try:
                if _count:
                    n = _rng.choice((1, 2, 3, 5, 10, 50, 300)) if _rng else POINTS
                    g["_T"] = bool(_ready or _sleep)
                    while n:
                        step(t.gen)
                        if t.waits:
                            break
                        n -= 1
                else:
                    g["_T"] = False
                    step(t.gen)
            except StopIteration as e:
                if t is first:
                    return e.value
                _finish(t, e.value or 0)
            except ThreadExit as e:
                _finish(t, e.status)
            else:
                t.sp, t.sl, t.errno = g["_sp"], g["_sl"], _errno()
                if not t.waits:
                    _ready.append(t)
            now = _time.time()
            if now - _slice > QUANTUM:
                await asyncio.sleep(0)
                _slice = now = _time.time()
            while (t := _next(now)) is None:
                if not (_sleep or _fds or _polled):
                    break
                await _idle(now)
                _slice = now = _time.time()
            if t is None:                       # main left by thrd_exit, the others are done
                return 0
    finally:
        _tick(False)
        for fd, write in list(_fds):
            _forget(fd, write)
        for t in list(_tasks.values()):
            if not _st:
                t.gen.close()
        _tasks.clear()
        _tasks[first.id] = first
        _sleep.clear()
        _ready.clear()
        _polled.clear()
        _loop = None


def _errno():
    return int.from_bytes(_mem.read_bytes(_lc.errno_location(), 4), "little")


def _next(now):
    """The task to run; None: all wait, or there are none."""
    if _sleep:
        for t in [t for t in _sleep if t.wake <= now]:
            expire(t)
    if _polled:
        for t, p in list(_polled.items()):
            if p.poll() is not None:
                del _polled[t]
                wake(t)
    if _ready:
        if _rng and len(_ready) > 1:
            k = _rng.randrange(len(_ready))
            t = _ready[k]
            del _ready[k]
            return t
        return _ready.popleft()
    if not (_sleep or _fds or _polled):
        left = [t for t in _tasks.values() if not t.done]
        if left:
            trap("deadlock: " + "; ".join(f"{t.name} waits for {t.waits}" for t in left))


async def _idle(now):
    """Until a descriptor is ready or the first of the sleepers wakes."""
    global _bell
    _bell = _loop.create_future()
    rest = [t.wake - now for t in _sleep] + [0.01] * bool(_polled)
    alarm = _loop.call_later(max(0, min(rest)), _ring) if rest else None
    try:
        await _bell
    finally:
        _bell = None
        if alarm:
            alarm.cancel()


def _ring():
    if _bell and not _bell.done():
        _bell.set_result(None)


# ---------------------------------------------------------------- waiting for the system

def can_wait():
    """Whether asyncio can tell when a descriptor is ready.  On Windows the call blocks."""
    return _sys.platform != "win32"


def others():
    """Whether there is a task to run while this one waits for the system."""
    return not _nested and _loop is not None and sum(not t.done for t in _tasks.values()) > 1


def _is_ready(fd, write):
    p = _select.poll()
    p.register(fd, _select.POLLOUT if write else _select.POLLIN)
    return bool(p.poll(0))                      # also when it is closed: the call says so


def ready(fd, what, write=False):
    """Until fd can be read (written) without a wait."""
    while not _is_ready(fd, write):             # again: another task may have been faster
        q = _fds.get((fd, write))
        if q is None:
            q = _fds[fd, write] = []
            (_loop.add_writer if write else _loop.add_reader)(fd, _forget, fd, write)
        q.append(_cur)
        yield from pause(what)


def _forget(fd, write):
    """fd is ready, or it is being closed: who waits for it looks again."""
    (_loop.remove_writer if write else _loop.remove_reader)(fd)
    for t in _fds.pop((fd, write), ()):
        wake(t)
    _ring()


def closing(fd):
    for write in False, True:
        if (fd, write) in _fds:
            _forget(fd, write)


_polled: dict = {}                              # task -> Popen, where there is no pidfd


def ended(p):
    """The return code of the process p (subprocess.Popen)."""
    if others() and p.poll() is None:
        try:
            fd = _os.pidfd_open(p.pid)
        except (AttributeError, OSError):
            _polled[_cur] = p
            yield from pause("the end of a process")
        else:
            try:
                yield from ready(fd, "the end of a process")
            finally:
                _os.close(fd)
    return p.wait()


def child(pid):
    """Until the child pid may have ended; 0: any of them, there is nothing to wait on."""
    try:
        fd = _os.pidfd_open(pid) if pid > 0 else None
    except (AttributeError, OSError):
        fd = None
    if fd is None:
        yield from sleep(0.01)
        return
    try:
        yield from ready(fd, "the end of a process")
    finally:
        _os.close(fd)


_gone: list = []


def forked():
    """In the child of a fork there is one task, the one that called it.  What the others hold
    stays held, their generators are not run any more."""
    global _ticking
    _ticking = False                            # a timer does not come along
    if _loop is None:
        return
    _gone.extend(t for t in _tasks.values() if t is not _cur)
    _tasks.clear()
    _tasks[_cur.id] = _cur
    for waiting in _ready, _sleep, _fds, _polled:
        waiting.clear()
    _g["_T"] = False
    # the epoll set is shared with the parent: the child needs its own, and nothing in it but
    # the loop's own socket; what else ran in the loop has stayed there too
    old = _loop._selector
    keys = [k for k in old.get_map().values() if k.fileobj is _loop._ssock]
    _loop._selector = type(old)()
    for k in keys:
        _loop._selector.register(k.fileobj, k.events, k.data)
    old.close()
    _loop._ready.clear()
    _loop._scheduled.clear()


def exec_clock(on):
    """Stop the clock of the quantum for an exec, or start it again; whether it ran."""
    was = _ticking
    if was != on:
        _tick(on)
    return was


def wake(t):
    t.waits = None
    if t.wake is not None:
        t.wake = None
        _sleep.remove(t)
    _ready.append(t)
    if _count:
        _g["_T"] = True                         # it was down while there was nobody to switch to


def expire(t):
    """Its time is up.  It leaves the line now, not when it runs again: who comes in between
    with a signal would wake it a second time, and that would end some later wait."""
    t.timedout = True
    if t.line is not None:
        t.line.remove(t)
    wake(t)


def pause(what, until=None, line=None):
    """The current task stops here until wake(it); False when `until` came first.  line: the
    queue it stands in."""
    t = _cur
    t.waits, t.timedout, t.line = what, False, line
    if until is not None:
        t.wake = until
        _sleep.append(t)
    yield
    return not t.timedout


def _body(gen):
    """The whole of a task: its function, then the destructors of its keys."""
    try:
        status = yield from gen
    except ThreadExit as e:
        status = e.status
    yield from _drop_keys()
    return status


def _main(gen):
    try:
        return (yield from gen)                 # the end of the program: no destructors
    except ThreadExit:
        yield from _drop_keys()
        raise


def _keys():
    """The destructors to call, with their values."""
    for _ in range(4):                          # TSS_DTOR_ITERATIONS
        vals, _cur.tss = _cur.tss, {}
        for key, v in vals.items():
            if v and _tss.get(key):
                yield _tss[key], v


def _drop_keys():
    for f, v in _keys():
        yield from GN[f](v)


def _finish(t, status):
    if t.block:
        _heap.free(t.block)
        if t.tp:
            _heap.free(t.tp)
    t.done, t.result = True, status
    if t.joiner:
        wake(t.joiner)
    if t.detached:
        del _tasks[t.id]
    if sum(not x.done for x in _tasks.values()) < 2:
        _tick(False)


_ticking = False


def _up(sig, frame):
    _g["_T"] = True


def _tick(on):
    global _ticking, _count
    if on and not _count and not _ticking:
        try:
            _signal.signal(_signal.SIGVTALRM, _up)
        except ValueError:                      # not in the main thread of Python
            _count = True
    if _count:
        _g["_T"] = on
    elif on != _ticking:
        _signal.setitimer(_signal.ITIMER_VIRTUAL, on and QUANTUM, on and QUANTUM)
        _ticking = on
        if not on:
            _g["_T"] = False


# ---------------------------------------------------------------- thrd

def create(func, arg, result=0):
    """A new task, or None: no memory."""
    b = _heap.malloc(STACK + 16)
    tls = _heap.malloc(_tls[1]) if b and _tls[1] else 0
    if not b or _tls[1] and not tls:
        _heap.free(b)
        return None
    f = GN[func]
    t = Task("", _st.Stack(lambda: _body_now(f, arg)) if _st else _body(f(arg)))
    t.name = f"task {t.id} ({f.__name__})"
    t.block, t.sl = b, b + 15 & -16
    t.sp = t.sl + STACK
    if tls:
        t.tp = tls
        _mem.write_bytes(tls, _tls[2])
    _tasks[t.id] = t
    _ready.append(t)
    _tick(True)
    return t


@cfunc
def thrd_create(thr, func, arg):
    t = create(func, arg)
    if t is None:
        return 3
    _mem.write_bytes(thr, t.id.to_bytes(8, "little"))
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
    yield from sleep(timespec(duration))
    if remaining:
        _mem.write_bytes(remaining, bytes(16))
    return 0


@cgen
def thrd_exit(res):
    raise ThreadExit(res)
    yield


def task(thr, what):
    t = _tasks.get(thr)
    if t is None or t.detached:
        trap(f"{what}: task {thr} was joined, detached or never made")
    return t


def detach(thr, what):
    t = task(thr, what)
    t.detached = True
    if t.done:
        del _tasks[thr]


def join(thr, what):
    """The result of the task."""
    t = task(thr, what)
    if t.joiner or t is _cur:
        trap(f"{what}: {t.name} is " + ("this task" if t is _cur else "joined already"))
    if not t.done:
        t.joiner = _cur
        yield from pause(f"the end of {t.name}")
    del _tasks[thr]
    return t.result


@cfunc
def thrd_detach(thr):
    detach(thr, "thrd_detach")
    return 0


@cgen
def thrd_join(thr, res):
    r = yield from join(thr, "thrd_join")
    if res:
        _mem.write_bytes(res, (r & 0xFFFFFFFF).to_bytes(4, "little"))
    return 0


def timespec(p):
    s, ns = (int.from_bytes(_mem.read_bytes(p + k, 8), "little", signed=True) for k in (0, 8))
    return s + ns / NS


# ---------------------------------------------------------------- mtx

class Mutex:
    __slots__ = "at", "recursive", "timed", "polite", "owner", "count", "queue", "starved"

    def __init__(self, at, recursive=False, timed=False, polite=False):
        self.at, self.recursive, self.timed = at, recursive, timed
        self.polite = polite                    # an error instead of a trap (ERRORCHECK)
        self.owner, self.count, self.queue = None, 0, _deque()
        self.starved = False                    # the next unlock gives it to the first in line


_numbers = _tickets = 0


def number(table, at, x):
    """Put x in the table and its number in the memory at `at`."""
    global _numbers
    _numbers += 1
    table[_numbers] = x
    _mem.u64[at >> 3] = _numbers
    return x


def mutex(m, what):
    """The mutex at m.  Zeros are PTHREAD_MUTEX_INITIALIZER, with the kind behind them."""
    x = _mtx.get(k := _mem.u64[m >> 3])
    if x is None:
        if k or not what.startswith("pthread"):
            trap(f"{what}: no mutex at {m:#x} (not initialised, or destroyed)")
        x = new_mutex(m, _mem.u64[(m >> 3) + 1])
    return x


def new_mutex(m, kind):
    return number(_mtx, m, Mutex(m, kind == 1, True, kind == 2))


def lock(x, what, until=None):
    """True; False when `until` came first; None: a polite mutex held by this task."""
    if x.owner is _cur:
        if x.recursive:
            x.count += 1
            return True
        if x.polite:
            return None
        trap(f"{what}: {_cur.name} already holds the mutex at {x.at:#x}")
    # A mutex let go is free for anyone, also for the task that has just let it go: cheaper than
    # a switch.  But the end of a quantum falls mostly inside the longest critical section,
    # so who was woken for nothing goes back to its place in line, by the ticket, and the
    # first one there is handed the mutex.
    global _tickets
    again = False
    while x.owner:
        if again:
            k = 0
            while k < len(x.queue) and x.queue[k].ticket < _cur.ticket:
                k += 1
            x.queue.insert(k, _cur)
            x.starved = True
        else:
            _tickets += 1
            _cur.ticket = _tickets
            x.queue.append(_cur)
        if not (yield from pause(f"the mutex at {x.at:#x} held by {x.owner.name}", until, x.queue)):
            return False
        if x.owner is _cur:
            return True
        again = True
    x.owner = _cur
    return True


def trylock(x):
    if x.owner is None:
        x.owner = _cur
    elif x.owner is _cur and x.recursive:
        x.count += 1
    else:
        return False
    return True


def unlock(x, what):
    """False: a polite mutex that this task does not hold."""
    if x.owner is not _cur:
        if x.polite or x.recursive and what.startswith("pthread"):
            return False
        trap(f"{what}: {_cur.name} does not hold the mutex at {x.at:#x}")
    if x.count:
        x.count -= 1
    else:
        x.owner = None
        if x.queue:
            t = x.queue.popleft()
            if x.starved:
                x.starved, x.owner = False, t
            wake(t)
    return True


def destroy_mutex(m, what):
    x = mutex(m, what)
    if x.owner:
        trap(f"{what}: the mutex at {m:#x} is held by {x.owner.name}")
    del _mtx[_mem.u64[m >> 3]]
    _mem.u64[m >> 3] = (1 << 64) - 1


@cfunc
def mtx_init(m, kind):
    number(_mtx, m, Mutex(m, bool(kind & 1), bool(kind & 2)))
    return 0


@cgen
def mtx_lock(m):
    yield from lock(mutex(m, "mtx_lock"), "mtx_lock")
    return 0


@cgen
def mtx_timedlock(m, t):
    x = mutex(m, "mtx_timedlock")
    if not x.timed:
        trap(f"mtx_timedlock: the mutex at {m:#x} is not mtx_timed")
    return 0 if (yield from lock(x, "mtx_timedlock", timespec(t))) else 4


@cfunc
def mtx_trylock(m):
    return 0 if trylock(mutex(m, "mtx_trylock")) else 1


@cfunc
def mtx_unlock(m):
    unlock(mutex(m, "mtx_unlock"), "mtx_unlock")
    return 0


@cfunc
def mtx_destroy(m):
    destroy_mutex(m, "mtx_destroy")


# ---------------------------------------------------------------- cnd

class Cond:
    __slots__ = "queue", "monotonic"

    def __init__(self, monotonic=False):
        self.queue, self.monotonic = _deque(), monotonic


def cond(c, what):
    """The condition variable at c.  Zeros are PTHREAD_COND_INITIALIZER."""
    x = _cnd.get(k := _mem.u64[c >> 3])
    if x is None:
        if k or not what.startswith("pthread"):
            trap(f"{what}: no condition variable at {c:#x} (not initialised, or destroyed)")
        x = new_cond(c)
    return x


def new_cond(c, monotonic=False):
    return number(_cnd, c, Cond(monotonic))


def signal(c, what):
    q = cond(c, what).queue
    if q:
        wake(q.popleft())


def broadcast(c, what):
    q = cond(c, what).queue
    while q:
        wake(q.popleft())


def wait(c, m, t, what):
    """False: the time t (address of a timespec) came first."""
    x, held = cond(c, what), mutex(m, what)
    until = None
    if t:
        until = timespec(t)
        if x.monotonic:
            until += _time.time() - _time.monotonic()
    if not unlock(held, what):
        trap(f"{what}: {_cur.name} does not hold the mutex at {m:#x}")
    x.queue.append(_cur)
    ok = yield from pause(f"the condition variable at {c:#x}", until, x.queue)
    yield from lock(held, what)
    return ok


def destroy_cond(c, what):
    if cond(c, what).queue:
        trap(f"{what}: tasks wait for the condition variable at {c:#x}")
    del _cnd[_mem.u64[c >> 3]]
    _mem.u64[c >> 3] = (1 << 64) - 1


@cfunc
def cnd_init(c):
    new_cond(c)
    return 0


@cfunc
def cnd_signal(c):
    signal(c, "cnd_signal")
    return 0


@cfunc
def cnd_broadcast(c):
    broadcast(c, "cnd_broadcast")
    return 0


@cgen
def cnd_wait(c, m):
    yield from wait(c, m, 0, "cnd_wait")
    return 0


@cgen
def cnd_timedwait(c, m, t):
    return 0 if (yield from wait(c, m, t, "cnd_timedwait")) else 4


@cfunc
def cnd_destroy(c):
    destroy_cond(c, "cnd_destroy")


# ---------------------------------------------------------------- once, tss

@cgen
def call_once(flag, func):
    if _mem.i32[flag >> 2] == 2:
        return
    q = _once.get(flag)
    if q is None:
        q = _once[flag] = _deque()
        yield from _call(func)
        _mem.i32[flag >> 2] = 2
        del _once[flag]
        while q:
            wake(q.popleft())
    else:
        q.append(_cur)
        yield from pause(f"call_once at {flag:#x}")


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
    for t in _tasks.values():
        t.tss.pop(key, None)


# ---------------------------------------------------------------- waiting on the clock

def sleep(seconds):
    """What pytask calls for sleep(), usleep(), nanosleep() of a program with tasks."""
    yield from pause("the clock", _time.time() + seconds)


def _lock_now(m, table=_mtx):
    x = table.get(_mem.u64[m >> 3])
    if x and x.owner is None:
        x.owner = _cur
        return 0


mtx_lock.fast = _lock_now


__all__ = [n for n, f in list(globals().items()) if hasattr(f, "__cfunc__")]
