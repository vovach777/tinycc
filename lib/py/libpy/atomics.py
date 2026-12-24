"""__atomic_* of LibPy: what the compiler calls for <stdatomic.h> and the GNU builtins.

Tasks (tasks.py) change only at the points of the program's own code, and nothing here is
one: a load, a computation and a store are atomic as they stand.  The orders of memory make
no difference on one processor; they are taken and ignored.
"""

from __future__ import annotations

from .abi import cfunc

_mem = None


def bind(mem):
    global _mem
    _mem = mem


_OPS = {
    "add": lambda x, y: x + y, "sub": lambda x, y: x - y, "or": lambda x, y: x | y,
    "xor": lambda x, y: x ^ y, "and": lambda x, y: x & y, "nand": lambda x, y: ~(x & y),
    "xchg": lambda x, y: y,
}


def _view(size):
    return {1: lambda: _mem.buf, 2: lambda: _mem.u16, 4: lambda: _mem.u32,
            8: lambda: _mem.u64}[size]


def _at(p, size):
    if p & size - 1:
        raise SystemExit(f"pygen: atomic access of {size} bytes at {p:#x}, not aligned")
    return p // size


def _rmw(op, new, size):
    f, view, mask = _OPS[op], _view(size), (1 << 8 * size) - 1

    def atomic(p, v, order=5):
        m, k = view(), _at(p, size)
        old = m[k]
        m[k] = r = f(old, v) & mask
        return r if new else old
    return atomic


def _load(size):
    view = _view(size)
    return lambda p, order=5: view()[_at(p, size)]


def _store(size):
    view, mask = _view(size), (1 << 8 * size) - 1

    def atomic(p, v, order=5):
        view()[_at(p, size)] = v & mask
    return atomic


def _cas(size):
    view, mask = _view(size), (1 << 8 * size) - 1

    def atomic(p, expected, v, weak=0, success=5, failure=5):
        m, k, e = view(), _at(p, size), _at(expected, size)
        if m[k] == m[e]:
            m[k] = v & mask
            return 1
        m[e] = m[k]
        return 0
    return atomic


__atomic_load_1 = cfunc(_load(1))
__atomic_store_1 = cfunc(_store(1))
__atomic_compare_exchange_1 = cfunc(_cas(1))
__atomic_fetch_add_1 = cfunc(_rmw("add", 0, 1))
__atomic_fetch_sub_1 = cfunc(_rmw("sub", 0, 1))
__atomic_fetch_or_1 = cfunc(_rmw("or", 0, 1))
__atomic_fetch_xor_1 = cfunc(_rmw("xor", 0, 1))
__atomic_fetch_and_1 = cfunc(_rmw("and", 0, 1))
__atomic_fetch_nand_1 = cfunc(_rmw("nand", 0, 1))
__atomic_add_fetch_1 = cfunc(_rmw("add", 1, 1))
__atomic_sub_fetch_1 = cfunc(_rmw("sub", 1, 1))
__atomic_or_fetch_1 = cfunc(_rmw("or", 1, 1))
__atomic_xor_fetch_1 = cfunc(_rmw("xor", 1, 1))
__atomic_and_fetch_1 = cfunc(_rmw("and", 1, 1))
__atomic_nand_fetch_1 = cfunc(_rmw("nand", 1, 1))
__atomic_exchange_1 = cfunc(_rmw("xchg", 0, 1))
__atomic_load_2 = cfunc(_load(2))
__atomic_store_2 = cfunc(_store(2))
__atomic_compare_exchange_2 = cfunc(_cas(2))
__atomic_fetch_add_2 = cfunc(_rmw("add", 0, 2))
__atomic_fetch_sub_2 = cfunc(_rmw("sub", 0, 2))
__atomic_fetch_or_2 = cfunc(_rmw("or", 0, 2))
__atomic_fetch_xor_2 = cfunc(_rmw("xor", 0, 2))
__atomic_fetch_and_2 = cfunc(_rmw("and", 0, 2))
__atomic_fetch_nand_2 = cfunc(_rmw("nand", 0, 2))
__atomic_add_fetch_2 = cfunc(_rmw("add", 1, 2))
__atomic_sub_fetch_2 = cfunc(_rmw("sub", 1, 2))
__atomic_or_fetch_2 = cfunc(_rmw("or", 1, 2))
__atomic_xor_fetch_2 = cfunc(_rmw("xor", 1, 2))
__atomic_and_fetch_2 = cfunc(_rmw("and", 1, 2))
__atomic_nand_fetch_2 = cfunc(_rmw("nand", 1, 2))
__atomic_exchange_2 = cfunc(_rmw("xchg", 0, 2))
__atomic_load_4 = cfunc(_load(4))
__atomic_store_4 = cfunc(_store(4))
__atomic_compare_exchange_4 = cfunc(_cas(4))
__atomic_fetch_add_4 = cfunc(_rmw("add", 0, 4))
__atomic_fetch_sub_4 = cfunc(_rmw("sub", 0, 4))
__atomic_fetch_or_4 = cfunc(_rmw("or", 0, 4))
__atomic_fetch_xor_4 = cfunc(_rmw("xor", 0, 4))
__atomic_fetch_and_4 = cfunc(_rmw("and", 0, 4))
__atomic_fetch_nand_4 = cfunc(_rmw("nand", 0, 4))
__atomic_add_fetch_4 = cfunc(_rmw("add", 1, 4))
__atomic_sub_fetch_4 = cfunc(_rmw("sub", 1, 4))
__atomic_or_fetch_4 = cfunc(_rmw("or", 1, 4))
__atomic_xor_fetch_4 = cfunc(_rmw("xor", 1, 4))
__atomic_and_fetch_4 = cfunc(_rmw("and", 1, 4))
__atomic_nand_fetch_4 = cfunc(_rmw("nand", 1, 4))
__atomic_exchange_4 = cfunc(_rmw("xchg", 0, 4))
__atomic_load_8 = cfunc(_load(8))
__atomic_store_8 = cfunc(_store(8))
__atomic_compare_exchange_8 = cfunc(_cas(8))
__atomic_fetch_add_8 = cfunc(_rmw("add", 0, 8))
__atomic_fetch_sub_8 = cfunc(_rmw("sub", 0, 8))
__atomic_fetch_or_8 = cfunc(_rmw("or", 0, 8))
__atomic_fetch_xor_8 = cfunc(_rmw("xor", 0, 8))
__atomic_fetch_and_8 = cfunc(_rmw("and", 0, 8))
__atomic_fetch_nand_8 = cfunc(_rmw("nand", 0, 8))
__atomic_add_fetch_8 = cfunc(_rmw("add", 1, 8))
__atomic_sub_fetch_8 = cfunc(_rmw("sub", 1, 8))
__atomic_or_fetch_8 = cfunc(_rmw("or", 1, 8))
__atomic_xor_fetch_8 = cfunc(_rmw("xor", 1, 8))
__atomic_and_fetch_8 = cfunc(_rmw("and", 1, 8))
__atomic_nand_fetch_8 = cfunc(_rmw("nand", 1, 8))
__atomic_exchange_8 = cfunc(_rmw("xchg", 0, 8))


@cfunc
def atomic_flag_test_and_set(p):
    return __atomic_exchange_1(p, 1)


@cfunc
def atomic_flag_test_and_set_explicit(p, order):
    return __atomic_exchange_1(p, 1)


@cfunc
def atomic_flag_clear(p):
    __atomic_store_1(p, 0)


@cfunc
def atomic_flag_clear_explicit(p, order):
    __atomic_store_1(p, 0)


@cfunc
def atomic_thread_fence(order):
    pass


@cfunc
def atomic_signal_fence(order):
    pass


@cfunc
def __atomic_is_lock_free(size, p):
    return int(size in (1, 2, 4, 8))


__all__ = [n for n in dir() if n.startswith(("__atomic_", "atomic_"))]
