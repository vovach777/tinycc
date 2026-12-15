#!/usr/bin/env python3
"""Pure-Python ELF64 dynamic loader & runner with a single flat memory fabric
(builtin_malloc / builtin_free / builtin_realloc / builtin_mem) and dlopen/dlsym/dlclose."""

import os
import struct
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from elf_ir import read_elf64_sections

DT_NULL = 0
DT_NEEDED = 1


class FlatMemoryFabric:
    """Process-wide single flat linear memory backing builtin_malloc / builtin_free.
    Local allocators (e.g. TLSFHeap in libpy.so) and static segments build on top of this fabric."""

    def __init__(self, initial_size: int = 1 << 20) -> None:
        self.mem = bytearray(initial_size)
        self.brk = 64  # reserve [0..63] so NULL (0) is never returned
        self.blocks: Dict[int, int] = {}  # ptr -> allocated size (aligned to 16)
        self.free_list: List[Tuple[int, int]] = []  # (ptr, size)

    def _ensure(self, end: int) -> None:
        if end > len(self.mem):
            new_len = len(self.mem)
            while new_len < end:
                new_len *= 2
            self.mem.extend(b"\x00" * (new_len - len(self.mem)))

    def malloc(self, size: int) -> int:
        n = max(16, (int(size) + 15) & ~15)
        for i, (ptr, fsz) in enumerate(self.free_list):
            if fsz >= n:
                self.free_list.pop(i)
                if fsz - n >= 16:
                    self.free_list.append((ptr + n, fsz - n))
                self.blocks[ptr] = n
                return ptr
        ptr = (self.brk + 15) & ~15
        self._ensure(ptr + n)
        self.brk = ptr + n
        self.blocks[ptr] = n
        return ptr

    def free(self, ptr: int) -> None:
        ptr = int(ptr)
        if ptr == 0:
            return
        sz = self.blocks.pop(ptr, None)
        if sz is None:
            return
        self.free_list.append((ptr, sz))
        self._coalesce()

    def realloc(self, ptr: int, new_size: int) -> int:
        ptr = int(ptr)
        if ptr == 0:
            return self.malloc(new_size)
        if new_size <= 0:
            self.free(ptr)
            return 0
        old_sz = self.blocks.get(ptr, 0)
        if new_size <= old_sz:
            return ptr
        new_ptr = self.malloc(new_size)
        self.mem[new_ptr : new_ptr + old_sz] = self.mem[ptr : ptr + old_sz]
        self.free(ptr)
        return new_ptr

    def _coalesce(self) -> None:
        if len(self.free_list) < 2:
            return
        self.free_list.sort()
        merged: List[Tuple[int, int]] = [self.free_list[0]]
        for ptr, sz in self.free_list[1:]:
            p0, s0 = merged[-1]
            if p0 + s0 == ptr:
                merged[-1] = (p0, s0 + sz)
            else:
                merged.append((ptr, sz))
        self.free_list = merged


def read_dt_needed(secs: Dict[str, bytes]) -> List[str]:
    dyn = secs.get(".dynamic")
    dynstr = secs.get(".dynstr")
    if not dyn or not dynstr:
        return []
    needed: List[str] = []
    for off in range(0, len(dyn) - 15, 16):
        tag, val = struct.unpack_from("<qQ", dyn, off)
        if tag == DT_NULL:
            break
        if tag == DT_NEEDED:
            nul = dynstr.find(b"\x00", val)
            name = dynstr[val : nul if nul != -1 else len(dynstr)].decode("utf-8", "replace")
            needed.append(name)
    return needed


def find_so(name: str, search_dirs: List[str]) -> str:
    if os.path.isabs(name) and os.path.exists(name):
        return name
    for d in search_dirs:
        cand = os.path.join(d, name)
        if os.path.exists(cand):
            return cand
    raise FileNotFoundError(f"Shared library not found: {name} (searched: {search_dirs})")


class ElfLoader:
    def __init__(self, search_dirs: List[str]) -> None:
        self.search_dirs = search_dirs
        self.fabric = FlatMemoryFabric()
        self.loaded: Dict[str, int] = {}  # realpath -> handle
        # handle -> (realpath, mod_exports, fini_fn, refcnt)
        self.handles: Dict[int, Tuple[str, Dict[str, Any], Optional[Callable[[], Any]], int]] = {}
        self.load_order: List[int] = []
        self.next_handle = 1
        self.last_error: Optional[str] = None

        def _signed(v: Any, bits: int) -> int:
            iv = int(v) & ((1 << bits) - 1)
            return iv - (1 << bits) if iv >= (1 << (bits - 1)) else iv

        self.ns: Dict[str, Any] = {
            "__name__": "__elf_main__",
            # C primitive casts
            "i8": lambda v: _signed(v, 8),
            "u8": lambda v: int(v) & 0xFF,
            "i16": lambda v: _signed(v, 16),
            "u16": lambda v: int(v) & 0xFFFF,
            "i32": lambda v: _signed(v, 32),
            "u32": lambda v: int(v) & 0xFFFFFFFF,
            "i64": lambda v: _signed(v, 64),
            "u64": lambda v: int(v) & 0xFFFFFFFFFFFFFFFF,
            "f32": float,
            "f64": float,
            # Single flat memory fabric
            "builtin_mem": self.fabric.mem,
            "builtin_malloc": self.fabric.malloc,
            "builtin_free": self.fabric.free,
            "builtin_realloc": self.fabric.realloc,
            # Dynamic linker API
            "dlopen": self.dlopen,
            "dlsym": self.dlsym,
            "dlclose": self.dlclose,
            "dlerror": self.dlerror,
        }

    def dlopen(self, path: str, flags: int = 0) -> int:
        try:
            resolved = find_so(path, self.search_dirs) if not os.path.exists(path) else path
            return self.load_elf(resolved)
        except Exception as exc:
            self.last_error = str(exc)
            return 0

    def dlsym(self, handle: int, name: str) -> Any:
        if handle == 0:
            return self.ns.get(name)
        entry = self.handles.get(handle)
        if not entry:
            self.last_error = f"invalid handle {handle}"
            return None
        return entry[1].get(name, self.ns.get(name))

    def dlclose(self, handle: int) -> int:
        entry = self.handles.get(handle)
        if not entry:
            return -1
        real, mod_exports, fini_fn, refcnt = entry
        refcnt -= 1
        if refcnt <= 0:
            if callable(fini_fn):
                fini_fn()
            del self.handles[handle]
            self.loaded.pop(real, None)
            if handle in self.load_order:
                self.load_order.remove(handle)
        else:
            self.handles[handle] = (real, mod_exports, fini_fn, refcnt)
        return 0

    def dlerror(self) -> Optional[str]:
        err = self.last_error
        self.last_error = None
        return err

    def finalize_all(self) -> None:
        """Run __elf_fini__ hooks in reverse load order (ELF .fini_array semantics)."""
        for h in reversed(list(self.load_order)):
            entry = self.handles.get(h)
            if entry and callable(entry[2]):
                entry[2]()
        self.load_order.clear()

    def load_elf(self, path: str) -> int:
        real = os.path.realpath(path)
        if real in self.loaded:
            h = self.loaded[real]
            r, mex, fini, cnt = self.handles[h]
            self.handles[h] = (r, mex, fini, cnt + 1)
            return h

        raw = open(real, "rb").read()
        secs = read_elf64_sections(raw)

        # 1. Recursively load DT_NEEDED dependencies first
        for dep in read_dt_needed(secs):
            dep_path = find_so(dep, self.search_dirs)
            self.load_elf(dep_path)

        # 2. Execute materialized .pycode section in its own module namespace
        #    seeded with the current global dynamic symbol table (self.ns).
        pycode = secs.get(".pycode")
        if not pycode:
            raise ValueError(f"ELF file {path} has no materialized .pycode section")

        mod_ns: Dict[str, Any] = dict(self.ns)
        before_keys = set(mod_ns.keys())
        code_obj = compile(pycode.decode("utf-8"), real, "exec")
        exec(code_obj, mod_ns)

        # Run optional module constructor
        init_fn = mod_ns.get("__elf_init__")
        if callable(init_fn) and "__elf_init__" not in before_keys:
            init_fn()

        fini_fn = mod_ns.get("__elf_fini__")
        if not (callable(fini_fn) and "__elf_fini__" not in before_keys):
            fini_fn = None

        # If the module provides explicit __elf_exports__, publish only those into global ns
        # (prevents internal Python helpers/builtins like open/pow/round from colliding).
        explicit_exports = mod_ns.get("__elf_exports__")
        if isinstance(explicit_exports, dict) and "__elf_exports__" not in before_keys:
            mod_exports = dict(explicit_exports)
        else:
            mod_exports = {
                k: mod_ns[k]
                for k in (set(mod_ns.keys()) - before_keys)
                if k not in ("__elf_init__", "__elf_fini__", "__elf_exports__")
            }

        self.ns.update(mod_exports)

        h = self.next_handle
        self.next_handle += 1
        self.loaded[real] = h
        self.handles[h] = (real, mod_exports, fini_fn, 1)
        self.load_order.append(h)
        return h


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: elf_run.py <app.elf> [args...]\n")
        sys.exit(2)

    exe_path = sys.argv[1]
    search_dirs = [os.path.dirname(os.path.abspath(exe_path))]
    env_ld = os.environ.get("LD_LIBRARY_PATH", "")
    if env_ld:
        search_dirs.extend(p for p in env_ld.split(":") if p)
    search_dirs.append(".")

    loader = ElfLoader(search_dirs)
    loader.load_elf(exe_path)

    entry = loader.ns.get("main")
    if entry is None:
        sys.stderr.write(f"No main() symbol found in {exe_path}\n")
        sys.exit(1)
    try:
        rc = entry()
    finally:
        loader.finalize_all()
    sys.exit((rc or 0) & 0xFF)


if __name__ == "__main__":
    main()
