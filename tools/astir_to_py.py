#!/usr/bin/env python3
"""
Materialize TinyCC TCC_TARGET_ASTIR (.astir) directly into clean Python `ast`.

Input has ZERO materialized registers — only real C params, locals, typed expressions,
and semantic blocks (@IF_COND/@IF_THEN/@IF_ELSE/@IF_END, @FOR_*, @WHILE_*, @DO_*, @BREAK, @CONTINUE, RETURN).
"""
from __future__ import annotations

import ast
import re
import sys


_FUNC_RE = re.compile(r"^FUNC\s+(\w+)\s*\(([^)]*)\)\s*->\s*(\w+)\s*\{$")
_SET_RE = re.compile(r"^SET\s+(\w+):(\w+)\s*=\s*(.+)$")


def _parse_expr(expr_str: str) -> ast.expr:
    return ast.parse(expr_str.strip(), mode="eval").body


def materialize_astir(text: str) -> ast.Module:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    idx = 0
    n = len(lines)

    prelude = ast.parse(
        "import sys as _sys, struct as _struct, math as _math\n"
        "def i8(x): x &= 0xff; return x - 0x100 if x & 0x80 else x\n"
        "def u8(x): return int(x) & 0xff\n"
        "def i16(x): x &= 0xffff; return x - 0x10000 if x & 0x8000 else x\n"
        "def u16(x): return int(x) & 0xffff\n"
        "def i32(x): x = int(x) & 0xffffffff; return x - 0x100000000 if x & 0x80000000 else x\n"
        "def u32(x): return int(x) & 0xffffffff\n"
        "def i64(x): x = int(x) & 0xffffffffffffffff; return x - 0x10000000000000000 if x & 0x8000000000000000 else x\n"
        "def u64(x): return int(x) & 0xffffffffffffffff\n"
        "_f32_mv = memoryview(bytearray(4)).cast('f')\n"
        "def f32(x, _mv=_f32_mv): _mv[0] = x; return _mv[0]\n"
        "def f64(x): return float(x)\n"
        "def _fdiv(a, b):\n"
        "    try: return a / b\n"
        "    except ZeroDivisionError:\n"
        "        return float('nan') if (a == 0.0 or a != a) else _math.copysign(_math.inf, _math.copysign(1.0, a) * _math.copysign(1.0, b))\n"
        "def _c_div(a, b): q = (-a if a < 0 else a) // (-b if b < 0 else b); return -q if (a < 0) ^ (b < 0) else q\n"
        "def _c_mod(a, b): r = (-a if a < 0 else a) % (-b if b < 0 else b); return -r if a < 0 else r\n"
    ).body

    def parse_cond(stop_tag: str) -> tuple[list[ast.stmt], ast.expr]:
        nonlocal idx
        setup: list[ast.stmt] = []
        cond: ast.expr = ast.Constant(value=True)
        while idx < n:
            ln = lines[idx]
            idx += 1
            if ln == stop_tag:
                return setup, cond
            if ln.startswith("COND "):
                cond = _parse_expr(ln[5:])
            else:
                st = parse_simple(ln)
                if st:
                    setup.append(st)
        return setup, cond

    def parse_simple(ln: str) -> ast.stmt | None:
        m = _SET_RE.match(ln)
        if m:
            vname, _vty, rhs = m.groups()
            return ast.Assign(targets=[ast.Name(id=vname, ctx=ast.Store())], value=_parse_expr(rhs))
        if ln.startswith("CALL "):
            return ast.Expr(value=_parse_expr(ln[5:]))
        if ln == "RETURN":
            return ast.Return(value=None)
        if ln.startswith("RETURN "):
            return ast.Return(value=_parse_expr(ln[7:]))
        return None

    def parse_block(stop_tags: set[str], for_step: list[ast.stmt] | None = None) -> tuple[list[ast.stmt], str | None]:
        nonlocal idx
        out: list[ast.stmt] = []
        while idx < n:
            ln = lines[idx]
            if ln in stop_tags:
                idx += 1
                return out, ln
            idx += 1
            if ln == "@IF_COND":
                setup, cond = parse_cond("@IF_THEN")
                out.extend(setup)
                then_b, end_t = parse_block({"@IF_ELSE", "@IF_END"}, for_step=for_step)
                else_b: list[ast.stmt] = []
                if end_t == "@IF_ELSE":
                    else_b, _ = parse_block({"@IF_END"}, for_step=for_step)
                out.append(ast.If(test=cond, body=then_b or [ast.Pass()], orelse=else_b))
            elif ln == "@WHILE_COND":
                setup, cond = parse_cond("@WHILE_BODY")
                body, _ = parse_block({"@WHILE_END"}, for_step=None)
                if not setup:
                    out.append(ast.While(test=cond, body=body or [ast.Pass()], orelse=[]))
                else:
                    lbody = setup + [ast.If(test=ast.UnaryOp(op=ast.Not(), operand=cond), body=[ast.Break()], orelse=[])] + body
                    out.append(ast.While(test=ast.Constant(value=True), body=lbody, orelse=[]))
            elif ln == "@FOR_COND":
                setup, cond = parse_cond("@FOR_STEP")
                step_b, _ = parse_block({"@FOR_BODY"}, for_step=None)
                body, _ = parse_block({"@FOR_END"}, for_step=step_b)
                if not setup:
                    out.append(ast.While(test=cond, body=(body + step_b) or [ast.Pass()], orelse=[]))
                else:
                    lbody = setup + [ast.If(test=ast.UnaryOp(op=ast.Not(), operand=cond), body=[ast.Break()], orelse=[])] + body + step_b
                    out.append(ast.While(test=ast.Constant(value=True), body=lbody, orelse=[]))
            elif ln == "@DO_BEGIN":
                body, _ = parse_block({"@DO_COND"}, for_step=None)
                setup, cond = parse_cond("@DO_END")
                lbody = body + setup + [ast.If(test=ast.UnaryOp(op=ast.Not(), operand=cond), body=[ast.Break()], orelse=[])]
                out.append(ast.While(test=ast.Constant(value=True), body=lbody, orelse=[]))
            elif ln == "@BREAK":
                out.append(ast.Break())
            elif ln == "@CONTINUE":
                if for_step:
                    out.extend(for_step)
                out.append(ast.Continue())
            else:
                st = parse_simple(ln)
                if st:
                    out.append(st)
        return out, None

    fn_defs: list[ast.FunctionDef] = []
    while idx < n:
        ln = lines[idx]
        m = _FUNC_RE.match(ln)
        if m:
            fname, params_str, _ret_ty = m.groups()
            idx += 1
            py_args: list[ast.arg] = []
            for p in params_str.split(","):
                p = p.strip()
                if p:
                    pname = p.split(":")[0].strip()
                    py_args.append(ast.arg(arg=pname))
            body, _ = parse_block({"}"})
            fn_defs.append(
                ast.FunctionDef(
                    name=fname,
                    args=ast.arguments(posonlyargs=[], args=py_args, kwonlyargs=[], kw_defaults=[], defaults=[]),
                    body=body or [ast.Pass()],
                    decorator_list=[],
                )
            )
        else:
            idx += 1

    epilog = ast.parse("if __name__ == '__main__':\n    _sys.exit(main() & 0xff)\n").body
    mod = ast.Module(body=prelude + fn_defs + epilog, type_ignores=[])
    ast.fix_missing_locations(mod)
    return mod


def main() -> None:
    if len(sys.argv) > 1:
        raw = open(sys.argv[1], "rb").read()
        if raw[:4] == b"\x7fELF":
            import os
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            from elf_ir import read_elf64_sections, decode_astir_section
            secs = read_elf64_sections(raw)
            src = decode_astir_section(secs[".astir"])
        else:
            src = raw.decode("utf-8")
    else:
        src = sys.stdin.read()
    mod = materialize_astir(src)
    py_src = ast.unparse(mod)
    if len(sys.argv) > 2:
        open(sys.argv[2], "w").write(py_src + "\n")
    else:
        print(py_src)


if __name__ == "__main__":
    main()
