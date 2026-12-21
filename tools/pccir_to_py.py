#!/usr/bin/env python3
"""
Dumb ABI-driven materializer for TinyCC TCC_TARGET_PCCIR (.pccir / ELF64 .pccir).

Zero knowledge of LibPy internals: all runtime init, memory access templates
(ld.*/st.*/ldu.*/stu.*/asg.*), heap/lifecycle ops, and external C symbol bindings
come verbatim from a single-line, indent-free ABI resource header (libpy_abi.h).

Missing ABI templates or unresolved external C symbols fail at link/materialize
time with AbiLinkError (never NameError at runtime).

API:
  - load_abi(path: Optional[str] = None) -> AbiSpec
  - materialize_pccir(text: str, abi: Optional[AbiSpec] = None) -> str
  - materialize_elf(raw: bytes, abi: Optional[AbiSpec] = None) -> str
  - materialize_file(path: str, abi: Optional[AbiSpec] = None) -> str
  - CLI: pccir_to_py.py [--abi path/to/libpy_abi.h] [input.o|input.pccir] [output.py]
"""
from __future__ import annotations

import ast
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# ---------- PCC IR type & opcode constants (matching tinycc/pccir-gen.c) ----------

T_VOID = 0
T_BOOL = 1
T_CHAR = 2
T_UCHAR = 3
T_SHORT = 4
T_USHORT = 5
T_INT = 6
T_UNSIGNED = 7
T_LONG = 8
T_ULONG = 9
T_LONGLONG = 10
T_ULONGLONG = 11
T_FLOAT = 12
T_DOUBLE = 13
T_LDOUBLE = 14
T_STRTY = 15
T_UNIONTY = 16

OP_NAME = 2
OP_ICON = 4
OP_FCON = 5
OP_REG = 6
OP_OREG = 7
OP_TEMP = 8
OP_PLUS = 10
OP_MINUS = 11
OP_DIV = 12
OP_MOD = 13
OP_MUL = 14
OP_AND = 15
OP_OR = 16
OP_ER = 17
OP_LS = 18
OP_RS = 19
OP_COMPL = 20
OP_UMUL = 23
OP_UMINUS = 24
OP_EQ = 25
OP_NE = 26
OP_LE = 27
OP_LT = 28
OP_GE = 29
OP_GT = 30
OP_ULE = 31
OP_ULT = 32
OP_UGE = 33
OP_UGT = 34
OP_CBRANCH = 35
OP_SCONV = 37
OP_PCONV = 38
OP_CALL = 41
OP_UCALL = 42
OP_STCALL = 45
OP_USTCALL = 46
OP_CM = 48
OP_ASSIGN = 49
OP_STASG = 50
OP_STARG = 51
OP_FORCE = 52
OP_GOTO = 54
OP_FUNARG = 57
OP_ADDROF = 58
OP_FLD = 59

LEAF_OPS = {OP_NAME, OP_ICON, OP_FCON, OP_REG, OP_OREG, OP_TEMP}
BINARY_OPS = {
    OP_PLUS, OP_MINUS, OP_DIV, OP_MOD, OP_MUL, OP_AND, OP_OR, OP_ER,
    OP_LS, OP_RS, OP_EQ, OP_NE, OP_LE, OP_LT, OP_GE, OP_GT,
    OP_ULE, OP_ULT, OP_UGE, OP_UGT, OP_CBRANCH, OP_CALL, OP_STCALL,
    OP_CM, OP_ASSIGN, OP_STASG,
}
COMPARE_OPS = {
    OP_EQ, OP_NE, OP_LE, OP_LT, OP_GE, OP_GT, OP_ULE, OP_ULT, OP_UGE, OP_UGT,
}

OP_SYMBOLS = {
    OP_PLUS: "+", OP_MINUS: "-", OP_MUL: "*", OP_DIV: "//", OP_MOD: "%",
    OP_AND: "&", OP_OR: "|", OP_ER: "^", OP_LS: "<<", OP_RS: ">>",
    OP_EQ: "==", OP_NE: "!=", OP_LE: "<=", OP_LT: "<", OP_GE: ">=", OP_GT: ">",
    OP_ULE: "<=", OP_ULT: "<", OP_UGE: ">=", OP_UGT: ">",
}

SETJMP_NAMES = {
    "_setjmp", "__setjmp", "___setjmp",
    "_sigsetjmp", "__sigsetjmp", "___sigsetjmp",
}

FAST_STACK_BYTES = 256 * 64  # 16 KiB
HEAP_FRAME_THRESHOLD = 256
_LOCAL_SYM_RE = re.compile(r"~([A-Za-z_][A-Za-z0-9_]*)")
_PLACEHOLDER_RE = re.compile(r"%([a-z][a-z0-9]*)")


# ---------- ABI Resource Loader & Link-Time Validator ----------

class AbiLinkError(Exception):
    """Raised at link/materialize time when an ABI template or external symbol is missing."""


@dataclass
class IntrinsicMeta:
    op: str
    func_name: str
    mode: str  # "inline" or "call"
    pure: bool = False
    const: bool = False
    params: List[str] = field(default_factory=list)
    template: str = ""


@dataclass
class AbiSpec:
    version: int = 0
    source_path: str = ""
    inits: List[str] = field(default_factory=list)
    ops: Dict[str, str] = field(default_factory=dict)
    syms: Dict[str, str] = field(default_factory=dict)  # c_name -> expr
    fns: Dict[str, str] = field(default_factory=dict)   # c_name -> single-line def
    intrinsics: Dict[str, IntrinsicMeta] = field(default_factory=dict)

    def emit(self, key: str, **kwargs: str) -> str:
        tmpl = self.ops.get(key)
        if tmpl is None:
            raise AbiLinkError(f"Missing ABI op template '{key}' in {self.source_path}")

        def repl(m: re.Match) -> str:
            pname = m.group(1)
            if pname not in kwargs:
                raise AbiLinkError(f"ABI op '{key}' expects placeholder '%{pname}'")
            return kwargs[pname]

        return _PLACEHOLDER_RE.sub(repl, tmpl)

    def has_symbol(self, name: str) -> bool:
        return name in self.syms or name in self.fns

    def emit_symbol_binding(self, name: str) -> str:
        if name in self.syms:
            return f"{name} = {self.syms[name]}"
        if name in self.fns:
            return self.fns[name]
        raise AbiLinkError(f"Unresolved external symbol '{name}' (not in ABI {self.source_path})")


_PRAGMA_ANY_RE = re.compile(r"^#\s*pragma\s+pyabi\b")
_PRAGMA_VERSION_RE = re.compile(r"^#\s*pragma\s+pyabi\s+version\s+(\d+)\s*$")
_PRAGMA_INIT_RE = re.compile(r'^#\s*pragma\s+pyabi\s+init\s+(".*")\s*$')
_PRAGMA_KV_RE = re.compile(r'^#\s*pragma\s+pyabi\s+(op|sym|fn)\s+([A-Za-z_][A-Za-z0-9_.]*)\s+(".*")\s*$')


def _check_single_line(kind: str, key: str, snippet: str, path: str, lineno: int) -> str:
    if "\n" in snippet or "\r" in snippet:
        raise AbiLinkError(f"{path}:{lineno}: ABI {kind} '{key}' must be single-line")
    if snippet != snippet.lstrip(" \t"):
        raise AbiLinkError(f"{path}:{lineno}: ABI {kind} '{key}' must not have leading indentation")
    return snippet


def find_default_abi() -> Path:
    env = os.environ.get("LIBPY_ABI")
    if env:
        p = Path(env)
        if p.is_file():
            return p
        raise AbiLinkError(f"LIBPY_ABI={env!r} does not exist")
    libpy_root = os.environ.get("LIBPY_ROOT")
    if libpy_root:
        cand = Path(libpy_root) / "libpy" / "include" / "libpy_abi.h"
        if cand.is_file():
            return cand
    here = Path(__file__).resolve().parent.parent / "include" / "libpy_abi.h"
    if here.is_file():
        return here
    raise AbiLinkError(f"Default ABI resource not found at {here} (set --abi or LIBPY_ABI)")


def load_abi(path: Optional[str] = None) -> AbiSpec:
    abi_path = Path(path) if path else find_default_abi()
    if not abi_path.is_file():
        raise AbiLinkError(f"ABI resource not found: {abi_path}")

    spec = AbiSpec(source_path=str(abi_path))
    for lineno, raw in enumerate(abi_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not _PRAGMA_ANY_RE.match(line):
            continue
        m = _PRAGMA_VERSION_RE.match(line)
        if m:
            spec.version = int(m.group(1))
            continue
        m = _PRAGMA_INIT_RE.match(line)
        if m:
            try:
                val = ast.literal_eval(m.group(1))
            except (SyntaxError, ValueError) as exc:
                raise AbiLinkError(f"{abi_path}:{lineno}: invalid init string literal: {exc}") from exc
            spec.inits.append(_check_single_line("init", f"line {lineno}", val, str(abi_path), lineno))
            continue
        m = _PRAGMA_KV_RE.match(line)
        if m:
            kind, key, lit = m.groups()
            try:
                val = ast.literal_eval(lit)
            except (SyntaxError, ValueError) as exc:
                raise AbiLinkError(f"{abi_path}:{lineno}: invalid {kind} '{key}' string literal: {exc}") from exc
            snip = _check_single_line(kind, key, val, str(abi_path), lineno)
            if kind == "op":
                spec.ops[key] = snip
            elif kind == "sym":
                spec.syms[key] = snip
            elif kind == "fn":
                spec.fns[key] = snip
            continue
        raise AbiLinkError(f"{abi_path}:{lineno}: malformed #pragma pyabi directive: {line!r}")

    if spec.version <= 0:
        raise AbiLinkError(f"ABI resource {abi_path} missing '#pragma pyabi version <N>'")
    return spec


def find_default_crt0() -> Path:
    env = os.environ.get("TCC_CRT0")
    if env:
        p = Path(env)
        if p.is_file():
            return p
        raise AbiLinkError(f"TCC_CRT0={env!r} does not exist")
    here = Path(__file__).resolve().parent / "crt0.py"
    if here.is_file():
        return here
    raise AbiLinkError(f"Default crt0.py not found at {here} (set --crt0 or TCC_CRT0)")


def _ast_inline_template(fn_node: ast.FunctionDef, params: List[str], path: str) -> str:
    """Extract a single-expression or single-statement inline template from a crt0 function AST."""
    body = fn_node.body
    # Skip leading docstring if present
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    if len(body) != 1:
        raise AbiLinkError(
            f"{path}:{fn_node.lineno}: @intrinsic(..., mode='inline') function '{fn_node.name}' "
            f"must have a single statement body (got {len(body)})"
        )
    stmt = body[0]
    if isinstance(stmt, ast.Return):
        if stmt.value is None:
            raise AbiLinkError(f"{path}:{fn_node.lineno}: inline '{fn_node.name}' has bare return")
        target_ast: ast.AST = stmt.value
    elif isinstance(stmt, (ast.Assign, ast.Expr)):
        target_ast = stmt
    else:
        raise AbiLinkError(
            f"{path}:{fn_node.lineno}: inline '{fn_node.name}' body must be return/assign/expr"
        )

    param_set = set(params)
    # Substitute parameter identifiers with unique sentinel tokens, unparse, then map to %<param>
    sentinels = {p: f"__CRT0_PARAM_{i}_{p}__" for i, p in enumerate(params)}

    class _ParamReplacer(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.AST:
            if node.id in param_set:
                return ast.copy_location(ast.Name(id=sentinels[node.id], ctx=node.ctx), node)
            return node

    # Clone via ast.parse(ast.unparse(...)) to avoid mutating caller AST
    cloned = ast.parse(ast.unparse(target_ast), mode="eval" if isinstance(stmt, ast.Return) else "exec")
    node_root = cloned.body if isinstance(stmt, ast.Return) else cloned.body[0]
    transformed = _ParamReplacer().visit(node_root)
    ast.fix_missing_locations(transformed)
    tmpl = ast.unparse(transformed)

    # Replace sentinels with %param (parenthesize when operand of >> / + / - / * etc.)
    for p, sent in sentinels.items():
        # Parenthesize parameter inside binary ops to preserve precedence safely
        tmpl = re.sub(rf"\b{re.escape(sent)}\b(?=\s*(?:>>|<<|\+|-|\*|/|&|\||\^))", f"(%{p})", tmpl)
        tmpl = re.sub(rf"(>>|<<|[+\-*/&|^])(\s*)\b{re.escape(sent)}\b", rf"\1\2(%{p})", tmpl)
        tmpl = tmpl.replace(sent, f"%{p}")
    return tmpl


def load_crt0(crt0_path: Optional[str] = None, sym_abi_path: Optional[str] = None,
              memops_path: Optional[str] = None) -> AbiSpec:
    """Load intrinsics statically (via AST) from the @intrinsic/@pure/@const decorators of
    the memory owner (libpy/memops.py, or `memops_path`) and of crt0.py."""
    cpath = Path(crt0_path) if crt0_path else find_default_crt0()
    if not cpath.is_file():
        raise AbiLinkError(f"crt0 resource not found: {cpath}")

    tree = ast.parse(cpath.read_text(encoding="utf-8"), filename=str(cpath))
    spec = AbiSpec(source_path=str(cpath))

    # Read CRT0_ABI_VERSION and CRT0_INIT statically
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            tname = node.targets[0].id
            if tname == "CRT0_ABI_VERSION":
                spec.version = int(ast.literal_eval(node.value))
            elif tname == "CRT0_INIT":
                inits = ast.literal_eval(node.value)
                if not isinstance(inits, list) or not all(isinstance(s, str) for s in inits):
                    raise AbiLinkError(f"{cpath}:{node.lineno}: CRT0_INIT must be a list of strings")
                spec.inits.extend(inits)

    if spec.version <= 0:
        raise AbiLinkError(f"{cpath}: missing CRT0_ABI_VERSION")

    # Inspect @intrinsic / @pure / @const decorators on top-level functions of crt0 and of
    # the memory owner (LibPy memops: ld/st/ldu/stu/asg/mem.* live with FlatMemory).
    if memops_path:
        mpath = Path(memops_path)
    else:
        import crt0 as _crt0_mod  # resolves LibPy exactly as the runtime does
        mpath = Path(_crt0_mod._memops.__file__)
    mtree = ast.parse(mpath.read_text(encoding="utf-8"), filename=str(mpath))
    # (memops first, so that a crt0 given with --crt0 can override an op.)
    for node, cpath in [(n, mpath) for n in mtree.body] + [(n, cpath) for n in tree.body]:
        if not isinstance(node, ast.FunctionDef):
            continue
        op_key: Optional[str] = None
        mode = "inline"
        is_pure = False
        is_const = False
        for dec in node.decorator_list:
            if isinstance(dec, ast.Name):
                if dec.id == "pure":
                    is_pure = True
                elif dec.id == "const":
                    is_const = True
                    is_pure = True
            elif isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name) and dec.func.id == "intrinsic":
                if not dec.args:
                    raise AbiLinkError(f"{cpath}:{node.lineno}: @intrinsic requires op key")
                op_key = str(ast.literal_eval(dec.args[0]))
                for kw in dec.keywords:
                    val = ast.literal_eval(kw.value)
                    if kw.arg == "mode":
                        mode = str(val)
                    elif kw.arg == "pure":
                        is_pure = is_pure or bool(val)
                    elif kw.arg == "const":
                        is_const = is_const or bool(val)
                        is_pure = is_pure or is_const
        if op_key is None:
            continue
        if mode not in ("inline", "call"):
            raise AbiLinkError(f"{cpath}:{node.lineno}: invalid mode {mode!r} on '{node.name}'")

        params = [a.arg for a in node.args.args]
        if mode == "inline":
            tmpl = _ast_inline_template(node, params, str(cpath))
        else:
            arg_list = ", ".join(f"%{p}" for p in params)
            tmpl = f"_crt0.{node.name}({arg_list})"

        spec.ops[op_key] = tmpl
        spec.intrinsics[op_key] = IntrinsicMeta(
            op=op_key,
            func_name=node.name,
            mode=mode,
            pure=is_pure,
            const=is_const,
            params=params,
            template=tmpl,
        )

    spec.ops.setdefault("sj.exc", "_LongJmp")

    # Load C external symbol bindings (libc/libm/stdio) from ABI header if available
    sym_abi = load_abi(sym_abi_path) if sym_abi_path else load_abi()
    spec.syms.update(sym_abi.syms)
    spec.fns.update(sym_abi.fns)
    return spec


# ---------- Type helpers ----------

def tybase(ty: int) -> int:
    return ty & 0x1F


def is_pointer(ty: int) -> bool:
    return (ty & 0x60) == 0x20


def is_unsigned(ty: int) -> bool:
    if is_pointer(ty):
        return True
    return tybase(ty) in (T_BOOL, T_UCHAR, T_USHORT, T_UNSIGNED, T_ULONG, T_ULONGLONG)


def is_float(ty: int) -> bool:
    return (not is_pointer(ty)) and tybase(ty) in (T_FLOAT, T_DOUBLE, T_LDOUBLE)


def is_f32(ty: int) -> bool:
    return (not is_pointer(ty)) and tybase(ty) == T_FLOAT


def is_sou(ty: int) -> bool:
    return (not is_pointer(ty)) and tybase(ty) in (T_STRTY, T_UNIONTY)


def objbytes(ty: int) -> int:
    if is_pointer(ty):
        return 8
    b = tybase(ty)
    if b in (T_BOOL, T_CHAR, T_UCHAR):
        return 1
    if b in (T_SHORT, T_USHORT):
        return 2
    if b in (T_INT, T_UNSIGNED, T_FLOAT):
        return 4
    if b in (T_LONG, T_ULONG, T_LONGLONG, T_ULONGLONG, T_DOUBLE, T_LDOUBLE):
        return 8
    return 0


def tybits(ty: int) -> int:
    if is_pointer(ty):
        return 64
    b = tybase(ty)
    if b == T_BOOL:
        return 1
    if b in (T_CHAR, T_UCHAR):
        return 8
    if b in (T_SHORT, T_USHORT):
        return 16
    if b in (T_INT, T_UNSIGNED):
        return 32
    if b in (T_LONG, T_ULONG, T_LONGLONG, T_ULONGLONG):
        return 64
    return 0


def deref_ty(ty: int) -> int:
    if (ty & 0x60) == 0x20:
        return (ty & 0x1F) | ((ty >> 2) & ~0x1F)
    return ty


def abi_type_key(ty: int) -> Tuple[str, int]:
    """Return (abi_type_suffix, align_shift) for PCCIR type."""
    if is_pointer(ty):
        return "u64", 3
    b = tybase(ty)
    return {
        T_CHAR: ("i8", 0), T_BOOL: ("u8", 0), T_UCHAR: ("u8", 0),
        T_SHORT: ("i16", 1), T_USHORT: ("u16", 1),
        T_INT: ("i32", 2), T_UNSIGNED: ("u32", 2),
        T_LONG: ("i64", 3), T_LONGLONG: ("i64", 3),
        T_ULONG: ("u64", 3), T_ULONGLONG: ("u64", 3),
        T_FLOAT: ("f32", 2), T_DOUBLE: ("f64", 3), T_LDOUBLE: ("f64", 3),
    }.get(b, ("u64", 3))


def wrap_expr(expr: str, ty: int, abi: AbiSpec) -> str:
    """Convert/wrap Python expression to exact C target type range at store/assign site."""
    if is_float(ty):
        return abi.emit("flt.f32", v=expr) if is_f32(ty) else f"float({expr})"
    if is_pointer(ty):
        return f"(({expr}) & _M64)"
    b = tybase(ty)
    if b == T_BOOL:
        return f"(1 if ({expr}) else 0)"
    bits = tybits(ty)
    if bits == 0:
        return expr
    if is_unsigned(ty):
        if bits == 32:
            return f"(({expr}) & _M32)"
        if bits == 64:
            return f"(({expr}) & _M64)"
        mask = (1 << bits) - 1
        return f"(({expr}) & 0x{mask:x})"
    if bits == 32:
        return f"(((({expr}) + _S32) & _M32) - _S32)"
    if bits == 64:
        return f"(((({expr}) + _S64) & _M64) - _S64)"
    half = 1 << (bits - 1)
    mask = (1 << bits) - 1
    return f"(((({expr}) + 0x{half:x}) & 0x{mask:x}) - 0x{half:x})"


def _int_type_range(ty: int) -> Optional[Tuple[int, int]]:
    """Return inclusive [lo, hi] range for an integer/pointer/bool C type, or None."""
    if is_float(ty):
        return None
    if is_pointer(ty):
        return (0, (1 << 64) - 1)
    b = tybase(ty)
    if b == T_BOOL:
        return (0, 1)
    bits = tybits(ty)
    if bits <= 0:
        return None
    if is_unsigned(ty):
        return (0, (1 << bits) - 1)
    half = 1 << (bits - 1)
    return (-half, half - 1)


def _range_fits(src_ty: int, dst_ty: int) -> bool:
    """True iff every value of C type `src_ty` is already a valid value of `dst_ty`."""
    if is_float(src_ty) or is_float(dst_ty):
        if is_float(src_ty) and is_float(dst_ty):
            # f32 -> f32/f64 and f64 -> f64 need no conversion
            return (not is_f32(dst_ty)) or is_f32(src_ty)
        return False
    sr = _int_type_range(src_ty)
    dr = _int_type_range(dst_ty)
    if sr is None or dr is None:
        return False
    return sr[0] >= dr[0] and sr[1] <= dr[1]


# ---------- IR AST & Data structures ----------

@dataclass
class Node:
    op: int
    ty: int
    val: int = 0
    rval: int = 0
    name: str = ""
    fpswap: bool = False
    ssz: int = 0
    sal: int = 0
    l: Optional["Node"] = None
    r: Optional["Node"] = None


@dataclass
class DataLine:
    kind: str  # LABEL, SKIP, BYTE, WORD, COMM, FLTF, FLTX
    name: str = ""
    val: int = 0
    sym: str = ""
    width: int = 0
    rest: str = ""
    ftype: int = 0
    w0: int = 0
    w1: int = 0


@dataclass
class FuncIR:
    name: str
    entry_lbl: int
    ret_lbl: int = -1
    autos: int = 8
    items: List[Tuple[str, object]] = field(default_factory=list)
    params_hint: List[Tuple[int, int]] = field(default_factory=list)
    stargs: List[Tuple[int, int]] = field(default_factory=list)
    laddrs: List[Tuple[int, int]] = field(default_factory=list)
    has_vararg: bool = False
    va_off: int = 0
    src_file: Optional[str] = None
    src_line: int = 0


# ---------- Parsers ----------

_DIR_WIDTH = {
    ".byte": 1, ".2byte": 2, ".short": 2, ".word": 2, ".value": 2,
    ".4byte": 4, ".long": 4, ".int": 4,
    ".8byte": 8, ".quad": 8, ".xword": 8,
}
_WIDTH_TO_UTYPE = {1: "u8", 2: "u16", 4: "u32", 8: "u64"}


def parse_data_line(ln: str) -> Optional[DataLine]:
    s = ln.rstrip("\r\n")
    if not s:
        return None
    if (s[0].isalpha() or s[0] == "_") and ":" in s:
        name, rest = s.split(":", 1)
        rest = rest.strip()
        if rest.startswith(".=.+"):
            return DataLine("SKIP", name=name, val=int(rest[4:].split()[0]))
        if rest.startswith(".byte "):
            return DataLine("BYTE", name=name, rest=rest[6:].strip())
        return DataLine("LABEL", name=name)
    if s.startswith(".align "):
        try:
            al = int(s.split()[1], 0)
            if al > 0:
                return DataLine("ALIGN", val=al)
        except Exception:
            pass
        return None
    if s.startswith(".comm "):
        parts = s[6:].strip().split(",")
        if len(parts) == 2:
            return DataLine("COMM", name=parts[0].strip(), val=int(parts[1].strip(), 8))
        return None
    if s.startswith(".byte "):
        return DataLine("BYTE", rest=s[6:].strip())
    if s.startswith("@x "):
        ps = s[3:].split()
        if len(ps) >= 3:
            return DataLine("FLTX", ftype=int(ps[0]), w0=int(ps[1], 16), w1=int(ps[2], 16))
        return None
    if s.startswith("@f ") or s.startswith("@d "):
        return DataLine("FLTF", name=s[1], rest=s[3:].strip())
    if s.startswith("*"):
        p = s[1:].strip()
        if p.startswith(".=.+"):
            return DataLine("SKIP", val=int(p[4:].split()[0]))
        w = 0
        if p.startswith("."):
            ps = p.split(None, 1)
            w = _DIR_WIDTH.get(ps[0], 0)
            p = ps[1].strip() if len(ps) > 1 else ""
        if not p:
            return None
        tok = p.split()[0]
        if tok[0].isdigit() or tok[0] == "-":
            return DataLine("WORD", width=w, val=int(tok))
        m = re.match(r"^([A-Za-z_.$][A-Za-z0-9_.$]*)([+-]\d+)?$", tok)
        if m:
            sym = m.group(1)
            off = int(m.group(2)) if m.group(2) else 0
            return DataLine("WORD", width=w, sym=sym, val=off)
        return DataLine("WORD", width=w, sym=tok, val=0)
    return None


def _parse_oct_bytes(rest: str) -> List[int]:
    return [int(tok.strip(), 8) & 0xFF for tok in rest.split(",") if tok.strip()]


class IRParser:
    def __init__(self, lines: List[str]):
        self.lines = lines
        self.n = len(lines)
        self.pos = 0

    def parse_node(self) -> Optional[Node]:
        if self.pos >= self.n or not self.lines[self.pos].startswith('" '):
            return None
        raw = self.lines[self.pos][2:].rstrip("\r\n")
        self.pos += 1

        fpswap = False
        ssz = 0
        sal = 0
        attr_idx = raw.find(" + ")
        main_part = raw
        if attr_idx != -1:
            attr_tokens = raw[attr_idx + 3 :].split()
            ai = 0
            while ai + 1 < len(attr_tokens):
                try:
                    at = int(attr_tokens[ai])
                    cnt = int(attr_tokens[ai + 1])
                except ValueError:
                    break
                ai += 2
                a0 = int(attr_tokens[ai]) if cnt > 0 and ai < len(attr_tokens) else 0
                a1 = int(attr_tokens[ai + 1]) if cnt > 1 and ai + 1 < len(attr_tokens) else 0
                ai += cnt
                if at == 1 and a0 == 1:
                    fpswap = True
                elif at == 7:
                    ssz = a0
                    sal = a1
            main_part = raw[:attr_idx]

        toks = main_part.split()
        op = int(toks[0])
        ty = int(toks[1])
        val = 0
        rval = 0
        name = ""

        if op in LEAF_OPS:
            if len(toks) > 3:
                t3 = toks[3]
                if t3[0].isdigit() or (t3[0] == "-" and len(t3) > 1 and t3[1].isdigit()):
                    val = int(t3)
                    if op in (OP_REG, OP_OREG, OP_TEMP) and len(toks) > 4:
                        rval = int(toks[4])
                    elif op in (OP_NAME, OP_ICON) and len(toks) > 4:
                        name = toks[4]
                else:
                    name = t3
        else:
            if len(toks) > 3:
                try:
                    rval = int(toks[3])
                except ValueError:
                    pass

        if op == OP_ICON and val == 0 and name and (name[0].isdigit() or (name[0] == "-" and len(name) > 1 and name[1].isdigit())):
            val = int(name)
            name = ""

        node = Node(op=op, ty=ty, val=val, rval=rval, name=name, fpswap=fpswap, ssz=ssz, sal=sal)
        if op not in LEAF_OPS:
            node.l = self.parse_node()
        if op in BINARY_OPS:
            node.r = self.parse_node()
        return node


# ---------- Frame & Node Helpers ----------

def is_framereg(n: Optional[Node]) -> bool:
    return n is not None and n.op == OP_REG and n.rval == 5


def is_slotplus(n: Optional[Node]) -> Optional[int]:
    if n is None:
        return None
    if n.op == OP_PLUS and is_framereg(n.l) and n.r and n.r.op == OP_ICON and not n.r.name and n.r.val >= 0:
        return n.r.val
    return None


def is_slotminus(n: Optional[Node]) -> Optional[int]:
    if n is None:
        return None
    if n.op == OP_MINUS and is_framereg(n.l) and n.r and n.r.op == OP_ICON and not n.r.name and n.r.val > 0:
        return n.r.val
    if n.op == OP_PLUS and is_framereg(n.l) and n.r and n.r.op == OP_ICON and not n.r.name and n.r.val < 0:
        return -n.r.val
    return None


def flatten_args(n: Optional[Node], out: List[Node]) -> None:
    if n is None:
        return
    if n.op == OP_CM:
        flatten_args(n.l, out)
        flatten_args(n.r, out)
    elif n.op == OP_FUNARG:
        if n.l is not None:
            out.append(n.l)
    else:
        out.append(n)


def match_setjmp_stmt(n: Optional[Node]) -> Optional[Tuple[Optional[Node], Node]]:
    if n is None:
        return None
    lhs: Optional[Node] = None
    call: Optional[Node] = None
    if n.op == OP_ASSIGN and n.r is not None:
        r = n.r
        if r.op == OP_STASG and r.l is not None:
            r = r.l
        if r.op == OP_CALL and r.l and r.l.op == OP_ICON and r.l.name in SETJMP_NAMES:
            lhs = n.l
            call = r
    elif n.op == OP_CALL and n.l and n.l.op == OP_ICON and n.l.name in SETJMP_NAMES:
        call = n
    if call is None:
        return None
    args: List[Node] = []
    flatten_args(call.r, args)
    if not args:
        return None
    return lhs, args[0]


# ---------- Dumb ABI-Driven Materializer ----------

class PccirMaterializer:
    def __init__(self, text: str, abi: AbiSpec, stack_bytes: int = FAST_STACK_BYTES):
        if "~" in text:
            text = _LOCAL_SYM_RE.sub(r"_u0_\1", text)
        self.lines = text.splitlines()
        self.abi = abi
        self.stack_bytes = stack_bytes or FAST_STACK_BYTES

        self.deffn: List[str] = []
        self.deffn_set: Set[str] = set()
        self.extfn: List[str] = []
        self.extfn_map: Dict[str, int] = {}
        self.used_ext_syms: List[str] = []
        self.used_ext_set: Set[str] = set()

        # Static objects: name -> [addr, size, cur_off]
        self.sobj_order: List[str] = []
        self.sobj: Dict[str, List[int]] = {}
        self.sobj_align: Dict[str, int] = {}
        self.acc_width: Dict[str, int] = {}
        self.static_end: int = 16

        self.funcs: List[FuncIR] = []
        self.data_lines: List[DataLine] = []
        self.main_np: int = 0
        self.have_main: bool = False

        # Per-function state
        self.cur_fn: Optional[FuncIR] = None
        self.poff: List[int] = []
        self.pw: Dict[int, int] = {}
        self.pty: Dict[int, int] = {}
        self.pbad: Set[int] = set()
        self.lbad: Set[int] = set()
        self.loc_ty: Dict[int, int] = {}
        self.memtemps: Dict[int, int] = {}

    def _use_external(self, name: str) -> None:
        if name in self.deffn_set or name in SETJMP_NAMES:
            return
        if not self.abi.has_symbol(name):
            raise AbiLinkError(
                f"Unresolved external symbol '{name}' (not defined in module and not exported by {self.abi.source_path})"
            )
        if name not in self.used_ext_set:
            self.used_ext_set.add(name)
            self.used_ext_syms.append(name)

    def _fn_id(self, name: str) -> int:
        if name in self.deffn_set:
            return self.deffn.index(name) + 1
        self._use_external(name)
        if name not in self.extfn_map:
            self.extfn.append(name)
            self.extfn_map[name] = len(self.deffn) + len(self.extfn)
        return self.extfn_map[name]

    def _stat_get(self, name: str) -> List[int]:
        if name not in self.sobj:
            self.sobj_order.append(name)
            self.sobj[name] = [0, 0, 0]
        return self.sobj[name]

    def _static_addr(self, name: str) -> Optional[int]:
        obj = self.sobj.get(name)
        return obj[0] if obj is not None else None

    def _parse_all(self) -> None:
        parser = IRParser(self.lines)
        cur_fn: Optional[FuncIR] = None

        while parser.pos < parser.n:
            ln = parser.lines[parser.pos]
            if not ln:
                parser.pos += 1
                continue

            if ln.startswith("! "):
                toks = ln[2:].split()
                entry_lbl = int(toks[2]) if len(toks) > 2 else 0
                fname = toks[5] if len(toks) > 5 else toks[-1]
                cur_fn = FuncIR(name=fname, entry_lbl=entry_lbl)
                if fname not in self.deffn_set:
                    self.deffn.append(fname)
                    self.deffn_set.add(fname)
                parser.pos += 1
                continue

            if ln.startswith("% "):
                toks = ln[2:].split()
                if cur_fn is not None:
                    cur_fn.autos = int(toks[0]) if len(toks) > 0 else 8
                    cur_fn.ret_lbl = int(toks[1]) if len(toks) > 1 else -1
                    self.funcs.append(cur_fn)
                    cur_fn = None
                parser.pos += 1
                continue

            if ln.startswith("$ "):
                if cur_fn is not None:
                    toks = ln[2:].split()
                    if toks and toks[0] == "@param" and len(toks) >= 4 and toks[1] == cur_fn.name:
                        cur_fn.params_hint.append((int(toks[2]), int(toks[3])))
                    elif toks and toks[0] == "@starg" and len(toks) >= 4 and toks[1] == cur_fn.name:
                        cur_fn.stargs.append((int(toks[2]), int(toks[3])))
                    elif toks and toks[0] == "@vararg" and len(toks) >= 3 and toks[1] == cur_fn.name:
                        cur_fn.has_vararg = True
                        cur_fn.va_off = int(toks[2])
                    elif toks and toks[0] == "@laddr" and len(toks) >= 4 and toks[1] == cur_fn.name:
                        cur_fn.laddrs.append((int(toks[2]), int(toks[3])))
                    elif toks and toks[0] == "@fline":
                        parts = ln[2:].strip().split(None, 2)
                        if len(parts) == 3:
                            cur_fn.src_line = int(parts[1])
                            cur_fn.src_file = parts[2]
                    elif toks and toks[0] == "@line":
                        parts = ln[2:].strip().split(None, 2)
                        if len(parts) == 3:
                            cur_fn.items.append(("line", (parts[2], int(parts[1]))))
                parser.pos += 1
                continue

            if ln.startswith("^ "):
                if cur_fn is not None:
                    cur_fn.items.append(("lbl", int(ln[2:].split()[0])))
                parser.pos += 1
                continue

            if ln.startswith('" '):
                node = parser.parse_node()
                if node is not None:
                    self._note_access_tree(node)
                    if cur_fn is not None:
                        cur_fn.items.append(("stmt", node))
                continue

            dl = parse_data_line(ln)
            if dl is not None:
                self.data_lines.append(dl)
            parser.pos += 1

    def _note_access_tree(self, n: Optional[Node]) -> None:
        if n is None:
            return
        if n.op == OP_NAME and n.name:
            w = objbytes(n.ty)
            if w > self.acc_width.get(n.name, 0):
                self.acc_width[n.name] = w
        self._note_access_tree(n.l)
        self._note_access_tree(n.r)

    def _measure_statics(self) -> None:
        cur: Optional[str] = None
        cur_off = 0
        pending_align = 8
        for d in self.data_lines:
            if d.kind == "ALIGN":
                if d.val > pending_align:
                    pending_align = d.val
                continue
            if d.kind == "LABEL":
                self._stat_get(d.name)
                if pending_align > self.sobj_align.get(d.name, 8):
                    self.sobj_align[d.name] = pending_align
                pending_align = 8
                cur = d.name
                cur_off = 0
                continue
            if d.kind == "COMM":
                obj = self._stat_get(d.name)
                if pending_align > self.sobj_align.get(d.name, 8):
                    self.sobj_align[d.name] = pending_align
                pending_align = 8
                if d.val > obj[1]:
                    obj[1] = d.val
                continue
            if d.kind in ("SKIP", "BYTE") and d.name:
                self._stat_get(d.name)
                if pending_align > self.sobj_align.get(d.name, 8):
                    self.sobj_align[d.name] = pending_align
                pending_align = 8
                cur = d.name
                cur_off = 0
            if cur is None:
                continue
            obj = self.sobj[cur]
            if d.kind == "WORD":
                w = d.width if d.width else self.acc_width.get(cur, 8)
                cur_off += (w or 8)
            elif d.kind == "BYTE":
                cur_off += len(_parse_oct_bytes(d.rest))
            elif d.kind == "FLTF":
                cur_off += 4 if d.name == "f" else 8
            elif d.kind == "FLTX":
                cur_off += 4 if d.ftype == T_FLOAT else 8
            elif d.kind == "SKIP":
                cur_off += d.val
            if cur_off > obj[1]:
                obj[1] = cur_off

        max_align = max([16] + list(self.sobj_align.values()))
        addr = max_align
        for name in self.sobj_order:
            obj = self.sobj[name]
            al = self.sobj_align.get(name, 8)
            addr = (addr + al - 1) & ~(al - 1)
            obj[0] = addr
            addr += obj[1] if obj[1] > 0 else 8
        self.static_end = addr

    def _emit_statics(self, out: List[str]) -> None:
        cur: Optional[str] = None
        for d in self.data_lines:
            if d.kind == "LABEL":
                cur = d.name if d.name in self.sobj else None
                if cur is not None:
                    self.sobj[cur][2] = 0
                continue
            if d.kind in ("SKIP", "BYTE") and d.name:
                cur = d.name if d.name in self.sobj else None
                if cur is not None:
                    self.sobj[cur][2] = 0
            if d.kind == "COMM" or cur is None:
                continue
            obj = self.sobj[cur]
            a = obj[0] + obj[2]
            if d.kind == "WORD":
                w = d.width if d.width else self.acc_width.get(cur, 8)
                if w == 0:
                    w = 8
                ukey = _WIDTH_TO_UTYPE.get(w, "u64")
                if d.sym:
                    t = self._static_addr(d.sym)
                    if d.sym in self.deffn_set or t is None:
                        self._use_external(d.sym)
                        val_expr = self.abi.emit("fn.to_addr", f=d.sym)
                    else:
                        val_expr = str(t + d.val)
                else:
                    val_expr = str(d.val & ((1 << (8 * w)) - 1) if w < 8 else (d.val & 0xFFFFFFFFFFFFFFFF))
                out.append(self.abi.emit(f"stu.{ukey}", a=str(a), v=val_expr))
                obj[2] += w
            elif d.kind == "BYTE":
                bs = _parse_oct_bytes(d.rest)
                if bs:
                    out.append(self.abi.emit("mem.put_raw", a=str(a), b=str(a + len(bs)), v=repr(bs)))
                    obj[2] += len(bs)
            elif d.kind == "FLTF":
                if d.name == "f":
                    v = self.abi.emit("flt.f32", v=self.abi.emit("flt.num", s=repr(d.rest)))
                    out.append(self.abi.emit("stu.f32", a=str(a), v=v))
                    obj[2] += 4
                else:
                    v = self.abi.emit("flt.num", s=repr(d.rest))
                    out.append(self.abi.emit("stu.f64", a=str(a), v=v))
                    obj[2] += 8
            elif d.kind == "FLTX":
                if d.ftype == T_FLOAT:
                    v = self.abi.emit("flt.f32", v=self.abi.emit("flt.dec", f="'f'", w0=f"0x{d.w0 & 0xffffffff:x}", w1=f"0x{d.w1 & 0xffffffff:x}"))
                    out.append(self.abi.emit("stu.f32", a=str(a), v=v))
                    obj[2] += 4
                else:
                    v = self.abi.emit("flt.dec", f="'d'", w0=f"0x{d.w0 & 0xffffffff:x}", w1=f"0x{d.w1 & 0xffffffff:x}")
                    out.append(self.abi.emit("stu.f64", a=str(a), v=v))
                    obj[2] += 8
            elif d.kind == "SKIP":
                obj[2] += d.val

    # ---------- Per-function analysis ----------

    def _analyze_func(self, fn: FuncIR) -> Tuple[int, int, bool, bool]:
        self.cur_fn = fn
        self.pw = {}
        self.pty = {}
        self.pbad = set()
        self.lbad = set()
        self.loc_ty = {}
        self.memtemps = {}

        for off, sz in fn.stargs:
            self.pw[off] = sz
            self.pty[off] = -1
            self.pbad.add(off)
        for off, ty in fn.params_hint:
            if off not in self.pty:
                self.pty[off] = ty
                self.pw[off] = objbytes(ty)

        lbad_ranges: List[Tuple[int, int]] = []
        for off, sz in fn.laddrs:
            lbad_ranges.append((off, sz))
            self.lbad.add(off)

        def in_starg(off: int) -> bool:
            return any(soff <= off < soff + ssz for soff, ssz in fn.stargs)

        def scan_node(n: Optional[Node]) -> None:
            if n is None:
                return
            if n.op == OP_ADDROF and n.l and n.l.op == OP_TEMP:
                self.memtemps.setdefault(n.l.rval, 0)
                return

            if n.op == OP_STASG:
                if n.l:
                    addr_l = n.l.l if n.l.op == OP_UMUL else n.l
                    po = is_slotplus(addr_l)
                    if po is not None:
                        self.pbad.add(po)
                    lo = is_slotminus(addr_l)
                    if lo is not None:
                        lbad_ranges.append((lo, max(n.ssz, 1)))
                        self.lbad.add(lo)
                if n.r:
                    po = is_slotplus(n.r)
                    if po is not None:
                        self.pbad.add(po)
                    lo = is_slotminus(n.r)
                    if lo is not None:
                        lbad_ranges.append((lo, max(n.ssz, 1)))
                        self.lbad.add(lo)
                scan_node(n.l)
                scan_node(n.r)
                return

            if n.op == OP_UMUL and n.l is not None:
                po = is_slotplus(n.l)
                if po is not None and not (fn.has_vararg and po >= fn.va_off):
                    if in_starg(po):
                        return
                    if po not in self.pty:
                        self.pty[po] = n.ty
                        self.pw[po] = objbytes(n.ty)
                    elif self.pty[po] != -1 and self.pty[po] != n.ty:
                        self.pbad.add(po)
                    return
                lo = is_slotminus(n.l)
                if lo is not None:
                    if is_sou(n.ty) or objbytes(n.ty) == 0:
                        self.lbad.add(lo)
                    elif lo in self.loc_ty and self.loc_ty[lo] != n.ty:
                        self.lbad.add(lo)
                    else:
                        self.loc_ty[lo] = n.ty
                    return

            po = is_slotplus(n)
            if po is not None:
                if not (fn.has_vararg and po >= fn.va_off) and not in_starg(po):
                    if po not in self.pty:
                        dt = deref_ty(n.ty)
                        self.pty[po] = dt
                        self.pw[po] = objbytes(dt)
                    self.pbad.add(po)
                return

            lo = is_slotminus(n)
            if lo is not None:
                dt = deref_ty(n.ty)
                lbad_ranges.append((lo, objbytes(dt) or 8))
                self.lbad.add(lo)
                return

            if n.op == OP_STARG and n.l is not None:
                lo2 = is_slotminus(n.l)
                if lo2 is not None:
                    lbad_ranges.append((lo2, max(n.ssz, 1)))
                    self.lbad.add(lo2)
                po2 = is_slotplus(n.l)
                if po2 is not None:
                    self.pbad.add(po2)

            scan_node(n.l)
            scan_node(n.r)

        for kind, obj in fn.items:
            if kind == "stmt":
                scan_node(obj)

        for lo, lty in list(self.loc_ty.items()):
            lsz = objbytes(lty) or 8
            l_start, l_end = -lo, -lo + lsz
            for bo, bsz in lbad_ranges:
                if l_start < -bo + bsz and -bo < l_end:
                    self.lbad.add(lo)
                    break

        if fn.has_vararg:
            for off in list(self.pty.keys()):
                if off >= fn.va_off:
                    del self.pty[off]
                    self.pw.pop(off, None)
                    self.pbad.discard(off)

        self.poff = sorted(self.pty.keys())

        psize = 0
        for off in self.poff:
            if off in self.pbad:
                e = off + ((self.pw[off] + 3) & ~3)
                if e > psize:
                    psize = e
        if fn.has_vararg and fn.va_off > psize:
            psize = fn.va_off
        psize = (psize + 15) & ~15

        frame = (fn.autos + 15) & ~15
        for tnum in sorted(self.memtemps.keys()):
            frame += 16
            self.memtemps[tnum] = frame
        frame = (frame + 15) & ~15

        def uses_fb(n: Optional[Node]) -> bool:
            if n is None:
                return False
            if n.op == OP_UMUL and n.l is not None:
                po = is_slotplus(n.l)
                if po is not None and po in self.pty and po not in self.pbad:
                    return False
                lo = is_slotminus(n.l)
                if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                    return False
            if is_framereg(n) or (n.op == OP_ADDROF and n.l and n.l.op == OP_TEMP):
                return True
            return uses_fb(n.l) or uses_fb(n.r)

        need_fb = bool(self.pbad) or fn.has_vararg or bool(self.memtemps)
        if not need_fb:
            for kind, obj in fn.items:
                if kind == "stmt" and uses_fb(obj):
                    need_fb = True
                    break

        hasframe = need_fb and (frame + psize > 0 or fn.has_vararg)
        heapframe = hasframe and (frame + psize > HEAP_FRAME_THRESHOLD)
        return frame, psize, hasframe, heapframe

    # ---------- Memory & Expression Emission (via ABI templates) ----------

    def _known_mod(self, addr_node: Optional[Node], const_addr: Optional[int] = None) -> Optional[int]:
        if const_addr is not None:
            return const_addr & 15
        if addr_node is None:
            return None
        if addr_node.op == OP_ICON:
            if addr_node.name:
                a = self._static_addr(addr_node.name)
                return ((a + addr_node.val) & 15) if a is not None else None
            return addr_node.val & 15
        lo = is_slotminus(addr_node)
        if lo is not None:
            return (-lo) & 15
        po = is_slotplus(addr_node)
        if po is not None:
            return po & 15
        if addr_node.op == OP_PLUS and addr_node.r and addr_node.r.op == OP_ICON and not addr_node.r.name:
            m = self._known_mod(addr_node.l)
            return ((m + addr_node.r.val) & 15) if m is not None else None
        if addr_node.op == OP_MINUS and addr_node.r and addr_node.r.op == OP_ICON and not addr_node.r.name:
            m = self._known_mod(addr_node.l)
            return ((m - addr_node.r.val) & 15) if m is not None else None
        return None

    def _fits_in_type(self, n: Optional[Node], dst_ty: int) -> bool:
        """True if `_emit_expr(n, ...)` is guaranteed to already lie in `dst_ty`'s exact range."""
        if n is None:
            return False
        op = n.op
        if op in (OP_PCONV, OP_FORCE):
            return self._fits_in_type(n.l, dst_ty)
        if op == OP_ICON:
            dr = _int_type_range(dst_ty)
            if dr is None:
                return False
            if n.name:
                a = self._static_addr(n.name)
                if n.name in self.deffn_set or a is None:
                    # fn.to_addr returns id(f) in [0, 2^64-1]
                    return dr[0] <= 0 and dr[1] >= (1 << 64) - 1
                val = a + n.val
                return dr[0] <= val <= dr[1]
            if is_unsigned(n.ty):
                bits = tybits(n.ty)
                val = n.val & ((1 << bits) - 1) if 0 < bits < 64 else (n.val & 0xFFFFFFFFFFFFFFFF)
            else:
                val = n.val
            return dr[0] <= val <= dr[1]
        if op == OP_NAME:
            if is_sou(n.ty) or objbytes(n.ty) == 0:
                a = self._static_addr(n.name)
                dr = _int_type_range(dst_ty)
                return a is not None and dr is not None and dr[0] <= (a + n.val) <= dr[1]
            # Scalar load from typed memory view: already in n.ty range
            return _range_fits(n.ty, dst_ty)
        if op == OP_UMUL:
            if n.l is None:
                return False
            if objbytes(n.ty) == 0 and not is_float(n.ty) and not is_pointer(n.ty):
                return self._fits_in_type(n.l, dst_ty)
            po = is_slotplus(n.l)
            if po is not None and po in self.pty and po not in self.pbad:
                return _range_fits(self.pty[po], dst_ty)
            lo = is_slotminus(n.l)
            if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                return _range_fits(self.loc_ty[lo], dst_ty)
            # Load from typed memory view / rd_u_*: already in n.ty range
            return _range_fits(n.ty, dst_ty)
        if op == OP_OREG and n.rval == 5:
            if n.val < 0:
                lo = -n.val
                if lo in self.loc_ty and lo not in self.lbad:
                    return _range_fits(self.loc_ty[lo], dst_ty)
                return _range_fits(n.ty, dst_ty)
            po = n.val
            if po in self.pty and po not in self.pbad:
                return _range_fits(self.pty[po], dst_ty)
            return _range_fits(n.ty, dst_ty)
        if op == OP_TEMP:
            if n.rval in self.memtemps:
                return _range_fits(n.ty, dst_ty)
            # Register temp holds value already wrapped to its type on assignment
            return _range_fits(n.ty, dst_ty)
        if op in COMPARE_OPS:
            dr = _int_type_range(dst_ty)
            return dr is not None and dr[0] <= 0 and dr[1] >= 1
        if op in (OP_SCONV, OP_UMINUS, OP_COMPL, OP_PLUS, OP_MINUS, OP_MUL, OP_AND, OP_OR, OP_ER, OP_LS, OP_DIV, OP_MOD):
            # These expressions already wrap their result to n.ty inside _emit_expr
            if not is_float(n.ty) and _range_fits(n.ty, dst_ty):
                return True
            if is_float(n.ty) and _range_fits(n.ty, dst_ty):
                return True
        return False

    def _wrap_if_needed(self, expr: str, node: Optional[Node], dst_ty: int) -> str:
        if self._fits_in_type(node, dst_ty):
            return expr
        return wrap_expr(expr, dst_ty, self.abi)

    def _emit_vload(self, ty: int, addr_expr: str, addr_node: Optional[Node] = None, const_addr: Optional[int] = None) -> str:
        tkey, sh = abi_type_key(ty)
        km = self._known_mod(addr_node, const_addr)
        op_prefix = "ldu" if (sh > 0 and km is not None and (km & ((1 << sh) - 1)) != 0) else "ld"
        return self.abi.emit(f"{op_prefix}.{tkey}", a=addr_expr)

    def _emit_vstore(self, ty: int, addr_expr: str, val_expr: str, addr_node: Optional[Node] = None, const_addr: Optional[int] = None) -> str:
        tkey, sh = abi_type_key(ty)
        # Store-range contract: compiler wraps/converts at store site; ABI primitive never masks.
        rhs = wrap_expr(val_expr, ty, self.abi)
        km = self._known_mod(addr_node, const_addr)
        op_prefix = "stu" if (sh > 0 and km is not None and (km & ((1 << sh) - 1)) != 0) else "st"
        return self.abi.emit(f"{op_prefix}.{tkey}", a=addr_expr, v=rhs)

    def _emit_saddr(self, n: Node) -> str:
        if n.op == OP_UMUL and n.l is not None:
            return self._emit_expr(n.l, n.l.ty)
        if n.op == OP_NAME:
            a = self._static_addr(n.name)
            if a is None:
                raise AbiLinkError(f"Unknown static object '{n.name}'")
            return str(a + n.val)
        return self._emit_expr(n, n.ty)

    def _emit_expr(self, n: Optional[Node], ctx_ty: int) -> str:
        if n is None:
            return "0"
        op = n.op
        ty = n.ty

        if op == OP_ICON:
            if n.name:
                a = self._static_addr(n.name)
                if n.name in self.deffn_set or a is None:
                    self._use_external(n.name)
                    return self.abi.emit("fn.to_addr", f=n.name)
                return str(a + n.val)
            if is_unsigned(ty):
                bits = tybits(ty)
                v = n.val & ((1 << bits) - 1) if 0 < bits < 64 else (n.val & 0xFFFFFFFFFFFFFFFF)
                return str(v)
            return str(n.val)

        if op == OP_NAME:
            a = self._static_addr(n.name)
            if a is None:
                raise AbiLinkError(f"Unknown static object '{n.name}'")
            if is_sou(ty) or objbytes(ty) == 0:
                return str(a + n.val)
            return self._emit_vload(ty, str(a + n.val), const_addr=a + n.val)

        if op == OP_TEMP:
            if n.rval in self.memtemps:
                return self._emit_vload(ty, f"fb - {self.memtemps[n.rval]}", const_addr=-self.memtemps[n.rval])
            return f"t{n.rval}"

        if op == OP_REG:
            return "fb" if n.rval == 5 else f"a{n.rval}"

        if op == OP_OREG:
            if n.rval == 5:
                if n.val < 0:
                    lo = -n.val
                    if lo in self.loc_ty and lo not in self.lbad:
                        return f"l{lo}"
                    return self._emit_vload(ty, f"fb - {lo}", const_addr=-lo)
                po = n.val
                if po in self.pty and po not in self.pbad:
                    return f"p{po}"
                return self._emit_vload(ty, f"fb + {po}", const_addr=po)
            return f"a{n.rval}"

        if op == OP_ADDROF:
            if n.l and n.l.op == OP_TEMP and n.l.rval in self.memtemps:
                return f"(fb - {self.memtemps[n.l.rval]})"
            raise AbiLinkError(f"Unsupported ADDROF on op {n.l.op if n.l else None}")

        if op == OP_UMUL:
            if n.l is None:
                return "0"
            if objbytes(ty) == 0 and not is_float(ty) and not is_pointer(ty):
                return self._emit_expr(n.l, ty)
            po = is_slotplus(n.l)
            if po is not None and po in self.pty and po not in self.pbad:
                return f"p{po}"
            lo = is_slotminus(n.l)
            if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                return f"l{lo}"
            return self._emit_vload(ty, self._emit_expr(n.l, n.l.ty), addr_node=n.l)

        if op == OP_STASG:
            return self.abi.emit("mem.copy", d=self._emit_saddr(n.l), s=self._emit_expr(n.r, n.r.ty), k=str(n.ssz))

        if op == OP_STARG:
            return self.abi.emit("mem.slice", a=self._emit_expr(n.l, n.l.ty), k=str(n.ssz))

        if op in (OP_CALL, OP_UCALL, OP_STCALL, OP_USTCALL):
            args: List[Node] = []
            if op in (OP_CALL, OP_STCALL) and n.r is not None:
                flatten_args(n.r, args)
            arg_strs = [self._emit_expr(a, a.ty) for a in args]
            if n.l and n.l.op == OP_ICON and n.l.name:
                if n.l.name in ("___tcc_align_check", "__tcc_align_check") and len(arg_strs) == 2:
                    return self.abi.emit("align.check", a=arg_strs[0], align=arg_strs[1])
                if n.l.name in ("___tcc_align_cast", "__tcc_align_cast") and len(arg_strs) == 2:
                    return self.abi.emit("align.cast", a=arg_strs[0], align=arg_strs[1])
                self._use_external(n.l.name)
                callee = n.l.name
            else:
                callee = self.abi.emit("fn.resolve", a=self._emit_expr(n.l, n.l.ty))
            return f"{callee}({', '.join(arg_strs)})"

        if op == OP_UMINUS:
            inner = self._emit_expr(n.l, ty)
            if is_float(ty):
                return self.abi.emit("flt.f32", v=f"-({inner})") if is_f32(ty) else f"(-({inner}))"
            return wrap_expr(f"-({inner})", ty, self.abi)

        if op == OP_COMPL:
            return wrap_expr(f"~({self._emit_expr(n.l, ty)})", ty, self.abi)

        if op == OP_SCONV:
            src = n.l
            if src is None:
                return "0"
            s_expr = self._emit_expr(src, src.ty)
            if is_float(ty):
                return self.abi.emit("flt.f32", v=s_expr) if is_f32(ty) else f"float({s_expr})"
            if is_float(src.ty):
                return wrap_expr(f"int({s_expr})", ty, self.abi)
            if tybase(ty) == T_BOOL and not is_pointer(ty):
                return f"(1 if ({s_expr}) else 0)"
            return self._wrap_if_needed(s_expr, src, ty)

        if op in (OP_PCONV, OP_FORCE):
            return self._emit_expr(n.l, ty)

        if op == OP_ASSIGN:
            lhs, rhs = n.l, n.r
            r_expr = self._emit_expr(rhs, lhs.ty if lhs else ty)
            if lhs is None:
                return r_expr
            if lhs.op == OP_TEMP and lhs.rval not in self.memtemps:
                return f"(t{lhs.rval} := {self._wrap_if_needed(r_expr, rhs, lhs.ty)})"
            if lhs.op == OP_REG:
                return f"(a{lhs.rval} := {r_expr})"
            if lhs.op == OP_UMUL and lhs.l is not None:
                po = is_slotplus(lhs.l)
                if po is not None and po in self.pty and po not in self.pbad:
                    return f"(p{po} := {self._wrap_if_needed(r_expr, rhs, lhs.ty)})"
                lo = is_slotminus(lhs.l)
                if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                    return f"(l{lo} := {self._wrap_if_needed(r_expr, rhs, lhs.ty)})"
            tkey, _ = abi_type_key(lhs.ty)
            return self.abi.emit(f"asg.{tkey}", a=self._emit_saddr(lhs), v=wrap_expr(r_expr, lhs.ty, self.abi))

        if op in BINARY_OPS:
            op_ty = n.l.ty if (op in COMPARE_OPS and n.l is not None) else ty
            if op in COMPARE_OPS and n.fpswap and is_float(op_ty) and OP_LE <= op <= OP_GT:
                inv = {OP_LE: ">", OP_LT: ">=", OP_GE: "<", OP_GT: "<="}[op]
                return f"(not (({self._emit_expr(n.l, op_ty)}) {inv} ({self._emit_expr(n.r, op_ty)})))"

            uns = is_unsigned(op_ty) or (OP_ULE <= op <= OP_UGT)
            le = self._emit_expr(n.l, op_ty)
            re_ = self._emit_expr(n.r, op_ty)

            if op in COMPARE_OPS:
                sym = OP_SYMBOLS[op]
                if not is_float(op_ty) and uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"(1 if (({le}) & {mask}) {sym} (({re_}) & {mask}) else 0)"
                return f"(1 if ({le}) {sym} ({re_}) else 0)"

            if is_f32(op_ty) and op in (OP_PLUS, OP_MINUS, OP_MUL, OP_DIV):
                key = {OP_PLUS: "flt.fadd", OP_MINUS: "flt.fsub", OP_MUL: "flt.fmul", OP_DIV: "flt.fdiv"}[op]
                return self.abi.emit(key, a=le, b=re_)

            if is_float(op_ty):
                if op == OP_DIV:
                    return self.abi.emit("flt.ddiv", a=le, b=re_)
                return f"(({le}) {OP_SYMBOLS[op]} ({re_}))"

            if op == OP_DIV:
                if uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"((({le}) & {mask}) // (({re_}) & {mask}))"
                return wrap_expr(self.abi.emit("int.tdiv", a=le, b=re_), op_ty, self.abi)

            if op == OP_MOD:
                if uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"((({le}) & {mask}) % (({re_}) & {mask}))"
                return wrap_expr(self.abi.emit("int.tmod", a=le, b=re_), op_ty, self.abi)

            if op == OP_RS:
                if uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"((({le}) & {mask}) >> ({re_}))"
                return f"(({le}) >> ({re_}))"

            if op == OP_LS:
                return wrap_expr(f"({le}) << ({re_})", op_ty, self.abi)

            sym = OP_SYMBOLS.get(op, "+")
            if op in (OP_PLUS, OP_MINUS, OP_MUL, OP_AND, OP_OR, OP_ER):
                return wrap_expr(f"({le}) {sym} ({re_})", op_ty, self.abi)
            return f"(({le}) {sym} ({re_}))"

        return "0"

    def _emit_stmt(self, n: Node, pad: str, out: List[str]) -> bool:
        op = n.op
        if op == OP_GOTO:
            out.append(f"{pad}pc = {n.l.val if n.l else 0}")
            out.append(f"{pad}continue")
            return True

        if op == OP_CBRANCH:
            cond = self._emit_expr(n.l, n.l.ty if n.l else T_INT)
            out.append(f"{pad}if {cond}:")
            out.append(f"{pad}    pc = {n.r.val if n.r else 0}")
            out.append(f"{pad}    continue")
            return False

        if op == OP_ASSIGN and n.l is not None and n.r is not None:
            lhs, rhs = n.l, n.r
            r_expr = self._emit_expr(rhs, lhs.ty)
            if lhs.op == OP_TEMP:
                if lhs.rval in self.memtemps:
                    off = self.memtemps[lhs.rval]
                    out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb - {off}', r_expr, const_addr=-off)}")
                else:
                    out.append(f"{pad}t{lhs.rval} = {self._wrap_if_needed(r_expr, rhs, lhs.ty)}")
                return False
            if lhs.op == OP_REG:
                out.append(f"{pad}a{lhs.rval} = {r_expr}")
                return False
            if lhs.op == OP_NAME:
                a = self._static_addr(lhs.name)
                if a is None:
                    raise AbiLinkError(f"Unknown static object '{lhs.name}'")
                out.append(f"{pad}{self._emit_vstore(lhs.ty, str(a + lhs.val), r_expr, const_addr=a + lhs.val)}")
                return False
            if lhs.op == OP_UMUL and lhs.l is not None:
                po = is_slotplus(lhs.l)
                if po is not None and po in self.pty and po not in self.pbad:
                    out.append(f"{pad}p{po} = {self._wrap_if_needed(r_expr, rhs, lhs.ty)}")
                    return False
                lo = is_slotminus(lhs.l)
                if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                    out.append(f"{pad}l{lo} = {self._wrap_if_needed(r_expr, rhs, lhs.ty)}")
                    return False
                out.append(f"{pad}{self._emit_vstore(lhs.ty, self._emit_expr(lhs.l, lhs.l.ty), r_expr, addr_node=lhs.l)}")
                return False
            if lhs.op == OP_OREG and lhs.rval == 5:
                if lhs.val < 0:
                    lo = -lhs.val
                    if lo in self.loc_ty and lo not in self.lbad:
                        out.append(f"{pad}l{lo} = {self._wrap_if_needed(r_expr, rhs, lhs.ty)}")
                    else:
                        out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb - {lo}', r_expr, const_addr=-lo)}")
                else:
                    po = lhs.val
                    if po in self.pty and po not in self.pbad:
                        out.append(f"{pad}p{po} = {self._wrap_if_needed(r_expr, rhs, lhs.ty)}")
                    else:
                        out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb + {po}', r_expr, const_addr=po)}")
                return False

        if op == OP_STASG:
            out.append(f"{pad}{self.abi.emit('mem.copy', d=self._emit_saddr(n.l), s=self._emit_expr(n.r, n.r.ty), k=str(n.ssz))}")
            return False

        out.append(f"{pad}{self._emit_expr(n, n.ty)}")
        return False

    def _emit_sj_assign(self, lhs: Node, val_expr: str, pad: str, out: List[str]) -> None:
        if lhs.op == OP_TEMP:
            if lhs.rval in self.memtemps:
                off = self.memtemps[lhs.rval]
                out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb - {off}', val_expr, const_addr=-off)}")
            else:
                out.append(f"{pad}t{lhs.rval} = {wrap_expr(val_expr, lhs.ty, self.abi)}")
            return
        if lhs.op == OP_REG:
            out.append(f"{pad}a{lhs.rval} = {val_expr}")
            return
        if lhs.op == OP_UMUL and lhs.l is not None:
            po = is_slotplus(lhs.l)
            if po is not None and po in self.pty and po not in self.pbad:
                out.append(f"{pad}p{po} = {wrap_expr(val_expr, lhs.ty, self.abi)}")
                return
            lo = is_slotminus(lhs.l)
            if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                out.append(f"{pad}l{lo} = {wrap_expr(val_expr, lhs.ty, self.abi)}")
                return
        out.append(f"{pad}{self._emit_vstore(lhs.ty, self._emit_saddr(lhs), val_expr)}")

    def _try_emit_unaligned_pair(self, st1: Node, st2: Node, pad: str, out: List[str]) -> bool:
        # Pattern 1: unaligned scalar load: STASG(slot <- src_ptr, sal=1) ; ASSIGN(temp <- *slot)
        if (
            st1.op == OP_STASG
            and st1.sal == 1
            and st1.ssz in (2, 4, 8)
            and st1.l is not None
            and st1.l.op == OP_UMUL
            and st1.l.l is not None
            and st1.r is not None
            and st2.op == OP_ASSIGN
            and st2.l is not None
            and st2.l.op == OP_TEMP
            and st2.l.rval not in self.memtemps
            and st2.r is not None
            and st2.r.op == OP_UMUL
            and st2.r.l is not None
        ):
            lo1 = is_slotminus(st1.l.l)
            lo2 = is_slotminus(st2.r.l)
            if lo1 is not None and lo1 == lo2:
                tkey, _ = abi_type_key(st2.r.ty)
                addr_expr = self._emit_expr(st1.r, st1.r.ty)
                out.append(f"{pad}t{st2.l.rval} = {self.abi.emit(f'ldu.{tkey}', a=addr_expr)}")
                return True
        # Pattern 2: unaligned scalar store: ASSIGN(*slot <- val) ; STASG(*dst_ptr <- slot, sal=1)
        if (
            st1.op == OP_ASSIGN
            and st1.l is not None
            and st1.l.op == OP_UMUL
            and st1.l.l is not None
            and st1.r is not None
            and st2.op == OP_STASG
            and st2.sal == 1
            and st2.ssz in (2, 4, 8)
            and st2.l is not None
            and st2.l.op == OP_UMUL
            and st2.l.l is not None
            and st2.r is not None
        ):
            lo1 = is_slotminus(st1.l.l)
            lo2 = is_slotminus(st2.r)
            if lo1 is not None and lo1 == lo2:
                tkey, _ = abi_type_key(st1.l.ty)
                addr_expr = self._emit_expr(st2.l.l, st2.l.l.ty)
                val_expr = self._emit_expr(st1.r, st1.l.ty)
                out.append(
                    f"{pad}{self.abi.emit(f'stu.{tkey}', a=addr_expr, v=wrap_expr(val_expr, st1.l.ty, self.abi))}"
                )
                return True
        return False

    def _emit_func(self, fn: FuncIR, out: List[str]) -> None:
        frame, psize, hasframe, heapframe = self._analyze_func(fn)

        if fn.name == "_main":
            self.have_main = True
            self.main_np = len(self.poff)

        sig_params = [f"p{off}=0" for off in self.poff]
        if fn.has_vararg:
            sig_params.append("*_va")
        if fn.src_file:
            out.append(f"\n#@line {fn.src_file}:{fn.src_line}")
            out.append(f"def {fn.name}({', '.join(sig_params)}):")
        else:
            out.append(f"\ndef {fn.name}({', '.join(sig_params)}):")

        has_sj = any(kind == "stmt" and match_setjmp_stmt(obj) is not None for kind, obj in fn.items)
        if (hasframe and not heapframe) or has_sj:
            out.append("    global SP")

        if hasframe:
            total = frame + psize
            if heapframe:
                sz_expr = f"{total} + ((len(_va) * 8 + 15) & ~15)" if fn.has_vararg else str(total)
                out.append(f"    _hf = {self.abi.emit('mem.alloc', n=sz_expr)}")
                out.append("    if not _hf: raise MemoryError('out of memory')")
                out.append(f"    fb = _hf + {frame}")
            else:
                out.append("    _sp0 = SP")
                if fn.has_vararg:
                    out.append(f"    _fsz = {total} + ((len(_va) * 8 + 15) & ~15)")
                    out.append("    _spn = _sp0 + _fsz")
                    alloc_expr = self.abi.emit("mem.alloc", n="_fsz")
                else:
                    out.append(f"    _spn = _sp0 + {total}")
                    alloc_expr = self.abi.emit("mem.alloc", n=str(total))
                out.append("    if _spn <= HP:")
                out.append(f"        fb = _sp0 + {frame}")
                out.append("        SP = _spn")
                out.append("        _hf = 0")
                out.append("    else:")
                out.append(f"        _hf = {alloc_expr}")
                out.append("        if not _hf: raise MemoryError('out of memory')")
                out.append(f"        fb = _hf + {frame}")
            out.append("    try:")
            fp = "        "
        else:
            fp = "    "

        out.append(f"{fp}t0 = 0")
        out.append(f"{fp}a0 = 0")
        for lo in sorted(self.loc_ty.keys()):
            if lo not in self.lbad:
                out.append(f"{fp}l{lo} = 0")

        for off in self.poff:
            pty = self.pty[off]
            if off not in self.pbad:
                if not is_pointer(pty) and not is_float(pty):
                    out.append(f"{fp}p{off} = {wrap_expr(f'p{off}', pty, self.abi)}")
            else:
                if pty == -1:
                    sz = self.pw[off]
                    out.append(f"{fp}{self.abi.emit('mem.put_bytes', a=f'fb + {off}', b=f'fb + {off + sz}', v=f'p{off}')}")
                else:
                    out.append(f"{fp}{self._emit_vstore(pty, f'fb + {off}', f'p{off}', const_addr=off)}")

        if fn.has_vararg:
            va_addr = f"fb + {fn.va_off} + _vi * 8"
            out.append(f"{fp}for _vi, _vv in enumerate(_va):")
            out.append(f"{fp}    if isinstance(_vv, float):")
            out.append(f"{fp}        {self.abi.emit('stu.f64', a=va_addr, v='_vv')}")
            out.append(f"{fp}    elif isinstance(_vv, (bytes, bytearray)):")
            out.append(f"{fp}        {self.abi.emit('mem.put_bytes', a=va_addr, b=f'{va_addr} + len(_vv)', v='_vv')}")
            out.append(f"{fp}    else:")
            out.append(f"{fp}        {self.abi.emit('stu.u64', a=va_addr, v='_vv & _M64')}")

        has_branch = any(kind == "stmt" and obj.op in (OP_GOTO, OP_CBRANCH) for kind, obj in fn.items)
        if not (has_branch or has_sj):
            ii = 0
            n_items = len(fn.items)
            while ii < n_items:
                kind, obj = fn.items[ii]
                if kind == "line":
                    out.append(f"{fp}#@line {obj[0]}:{obj[1]}")
                    ii += 1
                elif kind == "stmt":
                    if (
                        ii + 1 < n_items
                        and fn.items[ii + 1][0] == "stmt"
                        and self._try_emit_unaligned_pair(obj, fn.items[ii + 1][1], fp, out)
                    ):
                        ii += 2
                        continue
                    self._emit_stmt(obj, fp, out)
                    ii += 1
                else:
                    ii += 1
            out.append(f"{fp}return a0")
        else:
            blocks: List[Tuple[int, List[Tuple[str, object]]]] = []
            cur_lbl = fn.entry_lbl
            cur_stmts: List[Tuple[str, object]] = []
            started = False
            sj_id = 0
            sj_lhs_list: List[Tuple[int, Optional[Node]]] = []

            for kind, obj in fn.items:
                if kind == "lbl":
                    if started:
                        blocks.append((cur_lbl, cur_stmts))
                        cur_stmts = []
                    cur_lbl = obj
                    started = True
                else:
                    started = True
                    cur_stmts.append((kind, obj))
            if started:
                blocks.append((cur_lbl, cur_stmts))

            if has_sj:
                new_blocks: List[Tuple[int, List[Tuple[str, object]]]] = []
                next_synth = 900000
                for lbl, stmts in blocks:
                    part: List[Tuple[str, object]] = []
                    cur_b_lbl = lbl
                    for st_kind, st in stmts:
                        if st_kind == "stmt" and match_setjmp_stmt(st) is not None:
                            part.append((st_kind, st))
                            new_blocks.append((cur_b_lbl, part))
                            next_synth += 1
                            cur_b_lbl = next_synth
                            part = []
                        else:
                            part.append((st_kind, st))
                    new_blocks.append((cur_b_lbl, part))
                blocks = new_blocks

            if has_sj:
                out.append(f"{fp}_sj = {{}}")
            entry = blocks[0][0] if blocks else fn.ret_lbl
            out.append(f"{fp}pc = {entry}")
            out.append(f"{fp}while True:")
            if has_sj:
                out.append(f"{fp}    try:")
                bp = fp + "        "
            else:
                bp = fp + "    "

            for bi, (lbl, stmts) in enumerate(blocks):
                kw = "if" if bi == 0 else "elif"
                out.append(f"{bp}{kw} pc == {lbl}:")
                sp = bp + "    "
                next_lbl = blocks[bi + 1][0] if bi + 1 < len(blocks) else None
                terminated = False

                has_block_stmt = any(k == "stmt" for k, _ in stmts)
                if lbl == fn.ret_lbl and not has_block_stmt:
                    for st_kind, st in stmts:
                        if st_kind == "line":
                            out.append(f"{sp}#@line {st[0]}:{st[1]}")
                    out.append(f"{sp}return a0")
                    terminated = True
                else:
                    si = 0
                    n_stmts = len(stmts)
                    while si < n_stmts:
                        st_kind, st = stmts[si]
                        if st_kind == "line":
                            out.append(f"{sp}#@line {st[0]}:{st[1]}")
                            si += 1
                            continue
                        if (
                            st_kind == "stmt"
                            and si + 1 < n_stmts
                            and stmts[si + 1][0] == "stmt"
                            and self._try_emit_unaligned_pair(st, stmts[si + 1][1], sp, out)
                        ):
                            si += 2
                            continue
                        si += 1
                        m = match_setjmp_stmt(st) if has_sj else None
                        if m is not None:
                            lhs, buf_node = m
                            sid = sj_id
                            sj_id += 1
                            sj_lhs_list.append((sid, lhs))
                            resume_lbl = next_lbl if next_lbl is not None else fn.ret_lbl
                            buf_expr = self._emit_expr(buf_node, buf_node.ty)
                            out.append(f"{sp}_sj[int({buf_expr})] = ({resume_lbl}, SP, {sid})")
                            if lhs is not None:
                                self._emit_sj_assign(lhs, "0", sp, out)
                            out.append(f"{sp}pc = {resume_lbl}")
                            out.append(f"{sp}continue")
                            terminated = True
                            break
                        if self._emit_stmt(st, sp, out):
                            terminated = True
                            break

                    if not terminated:
                        if lbl == fn.ret_lbl or next_lbl is None:
                            out.append(f"{sp}return a0")
                        else:
                            out.append(f"{sp}pc = {next_lbl}")

            if has_sj:
                ep = fp + "    "
                out.append(f"{ep}except {self.abi.emit('sj.exc')} as _lj:")
                out.append(f"{ep}    _sje = _sj.get(_lj.buf)")
                out.append(f"{ep}    if _sje is None: raise")
                out.append(f"{ep}    pc = _sje[0]")
                out.append(f"{ep}    SP = _sje[1]")
                first_sj = True
                for sid, lhs in sj_lhs_list:
                    if lhs is None:
                        continue
                    kw = "if" if first_sj else "elif"
                    first_sj = False
                    out.append(f"{ep}    {kw} _sje[2] == {sid}:")
                    self._emit_sj_assign(lhs, "_lj.val", ep + "        ", out)
                out.append(f"{ep}    continue")

        if hasframe:
            out.append("    finally:")
            if heapframe:
                out.append(f"        {self.abi.emit('mem.free', a='_hf')}")
            else:
                out.append("        if _hf:")
                out.append(f"            {self.abi.emit('mem.free', a='_hf')}")
                out.append("        else:")
                out.append("            SP = _sp0")

    def materialize(self) -> str:
        self._parse_all()
        self._measure_statics()

        fn_out: List[str] = []
        for fn in self.funcs:
            self._emit_func(fn, fn_out)

        stat_out: List[str] = []
        self._emit_statics(stat_out)

        # Assemble final module: ABI init -> referenced external bindings -> functions -> statics -> FTAB -> main
        out: List[str] = [
            f"# generated by tinycc/tools/pccir_to_py.py (ABI v{self.abi.version})",
            "import sys as _sys, os as _os",
            "_sys.setrecursionlimit(100000)",
            "_M32, _S32, _M64, _S64 = 0xffffffff, 0x80000000, 0xffffffffffffffff, 1 << 63",
        ]
        out.extend(self.abi.inits)

        if self.used_ext_syms:
            out.append("")
            for sym in self.used_ext_syms:
                out.append(self.abi.emit_symbol_binding(sym))

        out.extend(fn_out)

        sp_init = (self.static_end + 63) & ~63
        out.append("\n# --- static data & hybrid stack ---")
        out.append(self.abi.emit("mem.reserve", n=str(sp_init)))
        out.append(self.abi.emit("mem.set_brk", n=str(sp_init)))
        out.append(f"_STACK_SZ = globals().get('_STACK_SIZE', {self.stack_bytes}) or {self.stack_bytes}")
        out.append(f"_STACK_BASE = {self.abi.emit('mem.alloc', n='_STACK_SZ')}")
        out.append("SP = _STACK_BASE")
        out.append("HP = SP + _STACK_SZ")
        out.extend(stat_out)

        # No per-module _FTAB: function pointers use process-wide crt0._FN via id(f)

        if self.have_main:
            out.append("\nif __name__ == '__main__':")
            out.append("    try:")
            if self.main_np > 0:
                out.append(f"        _argc, _argvp = {self.abi.emit('mem.mkargv', v='_sys.argv')}")
                args = ["_argc" if i == 0 else ("_argvp" if i == 1 else "0") for i in range(self.main_np)]
                out.append(f"        _r = _main({', '.join(args)})")
            else:
                out.append("        _r = _main()")
            out.append("    finally:")
            out.append(f"        {self.abi.emit('mem.close')}")
            out.append("    if _os.environ.get('PCC_ECHO_RESULT'):")
            out.append("        print(_r, file=_sys.stderr)")
            out.append("    _sys.exit(_r & 0xffffffff)")

        return "\n".join(out) + "\n"


def materialize_pccir(text: str, abi: Optional[AbiSpec] = None, stack_bytes: int = FAST_STACK_BYTES) -> str:
    """Materialize textual .pccir into standalone Python source using crt0.py or an explicit ABI."""
    return PccirMaterializer(text, abi or load_crt0(), stack_bytes=stack_bytes).materialize()


def materialize_elf(raw: bytes, abi: Optional[AbiSpec] = None) -> str:
    """Decode ELF64 .pccir section and materialize into standalone Python source."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from elf_ir import read_elf64_sections, read_elf64_stack_size, decode_pccir_section

    secs = read_elf64_sections(raw)
    if ".pccir" not in secs:
        raise ValueError("ELF file has no .pccir section")
    stack_sz = read_elf64_stack_size(raw) or FAST_STACK_BYTES
    return materialize_pccir(decode_pccir_section(secs[".pccir"]), abi=abi, stack_bytes=stack_sz)


def materialize_file(path: str, abi: Optional[AbiSpec] = None) -> str:
    """Materialize either a .pccir text file or an ELF64 .o/exe with a .pccir section."""
    raw = open(path, "rb").read()
    if raw[:4] == b"\x7fELF":
        return materialize_elf(raw, abi=abi)
    return materialize_pccir(raw.decode("utf-8"), abi=abi)


def exec_module(
    py_src: str,
    default_filename: str = "<pccir>",
    ns: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Compile and execute materialized Python with C `#@line` debug info."""
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import crt0

    mod_ns: Dict[str, object] = {"__name__": "__pccir_mod__"}
    if ns:
        mod_ns.update(ns)
    code_obj = crt0.compile_c_py(py_src, default_filename)
    exec(code_obj, mod_ns)
    return mod_ns


def main() -> None:
    args = sys.argv[1:]
    abi_path: Optional[str] = None
    crt0_path: Optional[str] = None
    while len(args) >= 2 and args[0] in ("--abi", "--crt0"):
        if args[0] == "--abi":
            abi_path = args[1]
        else:
            crt0_path = args[1]
        args = args[2:]
    try:
        if abi_path is not None:
            abi = load_abi(abi_path)
        else:
            abi = load_crt0(crt0_path)
        if len(args) >= 1:
            py_src = materialize_file(args[0], abi=abi)
        else:
            py_src = materialize_pccir(sys.stdin.read(), abi=abi)
    except AbiLinkError as err:
        sys.stderr.write(f"pccir_to_py: ABI link error: {err}\n")
        sys.exit(1)
    if len(args) >= 2:
        open(args[1], "w", encoding="utf-8").write(py_src)
    else:
        sys.stdout.write(py_src)


if __name__ == "__main__":
    main()
