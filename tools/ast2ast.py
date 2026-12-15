#!/usr/bin/env python3
"""
AST-to-AST C99 -> Python AST prototype translator with goto-graph -> try/except lowering.

Usage:
    python3 tools/ast2ast.py [input.c] [--out out.py] [--report]
"""
from __future__ import annotations

import ast
import collections
import pathlib
import re
import subprocess
import sys
from typing import Any

import pycparser
from pycparser import c_ast


def preprocess_tcc(tinycc_dir: pathlib.Path, libpy_inc: pathlib.Path, pcc_inc: pathlib.Path) -> str:
    cmd = [
        "gcc", "-E", "-P", "-nostdinc",
        "-I", str(tinycc_dir),
        "-I", str(libpy_inc),
        "-I", str(pcc_inc),
        "-DONE_SOURCE=1",
        "-DTCC_TARGET_PCCIR",
        "-DCONFIG_TCC_STATIC",
        "-DCONFIG_TCC_BACKTRACE=0",
        "-DCONFIG_TCC_BCHECK=0",
        "-DCONFIG_TCC_SEMLOCK=0",
        "-D__attribute__(x)=",
        "-D__inline__=inline",
        "-D__inline=inline",
        "-D__extension__=",
        "-D__restrict=",
        str(tinycc_dir / "tcc.c"),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, check=True)
    text = r.stdout
    text = re.sub(
        r"__builtin_va_arg\s*\(\s*\(([^)]+)\)\s*,\s*([^)]+)\)",
        r"(*(\2 *)__tcc_va_arg(\1, sizeof(\2)))",
        text,
    )
    return (
        "typedef void *__builtin_va_list;\n"
        "void *__tcc_va_arg(void *ap, unsigned long sz);\n"
        + text
    )


def analyze_goto_graph(fn: c_ast.FuncDef) -> dict[str, Any]:
    """Build AST nesting path for every Label and Goto in a function."""
    labels: dict[str, list[tuple[int, int]]] = {}
    gotos: list[tuple[str, list[tuple[int, int]]]] = []

    def walk(node: c_ast.Node | None, path: list[tuple[int, int]]) -> None:
        if node is None:
            return
        if isinstance(node, c_ast.Compound):
            cid = id(node)
            for idx, item in enumerate(node.block_items or []):
                walk(item, path + [(cid, idx)])
        elif isinstance(node, c_ast.Label):
            labels[node.name] = path
            walk(node.stmt, path)
        elif isinstance(node, c_ast.Goto):
            gotos.append((node.name, path))
        elif isinstance(node, (c_ast.Case, c_ast.Default)):
            bpath = path + [(id(node), -1)]
            for s in (node.stmts or []):
                walk(s, bpath)
        else:
            is_ctrl = isinstance(node, (c_ast.If, c_ast.While, c_ast.For, c_ast.DoWhile, c_ast.Switch))
            npath = path + [(id(node), -1)] if is_ctrl else path
            for _, child in node.children():
                walk(child, npath)

    walk(fn.body, [])
    if not gotos:
        return {"kind": "clean", "fwd": 0, "bwd": 0, "into": 0, "into_labels": [], "label_modes": {}}

    fwd = bwd = into = 0
    into_labels: set[str] = set()
    label_modes: dict[str, set[str]] = collections.defaultdict(set)

    for name, gpath in gotos:
        if name not in labels:
            continue
        lpath = labels[name]
        if (
            lpath
            and lpath[-1][1] >= 0
            and len(gpath) >= len(lpath)
            and gpath[: len(lpath) - 1] == lpath[:-1]
        ):
            l_cid, l_idx = lpath[-1]
            g_cid, g_idx = gpath[len(lpath) - 1]
            if l_cid == g_cid:
                if l_idx > g_idx:
                    fwd += 1
                    label_modes[name].add("fwd")
                else:
                    bwd += 1
                    label_modes[name].add("bwd")
                continue
        into += 1
        into_labels.add(name)
        label_modes[name].add("into")

    if into > 0:
        kind = "into_block"
    elif bwd > 0:
        kind = "backward_try"
    else:
        kind = "forward_try"

    return {
        "kind": kind,
        "fwd": fwd,
        "bwd": bwd,
        "into": into,
        "into_labels": sorted(into_labels),
        "label_modes": {k: sorted(v) for k, v in label_modes.items()},
    }


def collect_semantic_blockers(ast_root: c_ast.FileAST) -> dict[str, list[str]]:
    """Scan all functions for C constructs that challenge pure AST-to-AST Python translation."""
    blockers: dict[str, list[str]] = collections.defaultdict(list)

    for ext in ast_root.ext:
        if not isinstance(ext, c_ast.FuncDef):
            continue
        fname = ext.decl.name
        seen_in_fn: set[str] = set()

        def flag(cat: str) -> None:
            if cat not in seen_in_fn:
                seen_in_fn.add(cat)
                blockers[cat].append(fname)

        def walk(n: c_ast.Node | None) -> None:
            if n is None:
                return
            if isinstance(n, c_ast.UnaryOp):
                if n.op == "&":
                    flag("addr_of (&x)")
                elif n.op == "*":
                    flag("deref (*p)")
                elif n.op == "sizeof":
                    flag("sizeof")
            elif isinstance(n, c_ast.StructRef):
                if n.type == "->":
                    flag("ptr_struct_ref (->)")
            elif isinstance(n, c_ast.Switch):
                # Check for fallthrough cases
                if isinstance(n.stmt, c_ast.Compound):
                    for item in (n.stmt.block_items or []):
                        if isinstance(item, c_ast.Case) and item.stmts:
                            last = item.stmts[-1]
                            if not isinstance(last, (c_ast.Break, c_ast.Return, c_ast.Goto)):
                                flag("switch_fallthrough")
                                break
            elif isinstance(n, c_ast.FuncCall):
                if isinstance(n.name, c_ast.ID):
                    if n.name.name in ("setjmp", "longjmp", "_setjmp", "sigsetjmp"):
                        flag("setjmp_longjmp")
                    elif n.name.name == "__tcc_va_arg":
                        flag("varargs (va_arg)")
                    elif n.name.name in ("memcpy", "memmove", "memset", "memcmp"):
                        flag("raw_mem_ops (memcpy/memset)")
                else:
                    flag("indirect_func_ptr_call")
            elif isinstance(n, c_ast.Union):
                flag("inline_union")
            elif isinstance(n, c_ast.CompoundLiteral):
                flag("compound_literal")
            elif isinstance(n, c_ast.Decl):
                if "static" in (n.storage or []):
                    flag("static_local")
                if n.bitsize is not None:
                    flag("bitfield")
            for _, ch in n.children():
                walk(ch)

        walk(ext.body)
    return dict(blockers)


# --- Prototype C-AST -> Python-AST emitter with goto -> try/except lowering ---

_BINOP_MAP: dict[str, ast.operator] = {
    "+": ast.Add(),
    "-": ast.Sub(),
    "*": ast.Mult(),
    "/": ast.FloorDiv(),
    "%": ast.Mod(),
    "<<": ast.LShift(),
    ">>": ast.RShift(),
    "&": ast.BitAnd(),
    "|": ast.BitOr(),
    "^": ast.BitXor(),
}

_CMP_MAP: dict[str, ast.cmpop] = {
    "==": ast.Eq(),
    "!=": ast.NotEq(),
    "<": ast.Lt(),
    "<=": ast.LtE(),
    ">": ast.Gt(),
    ">=": ast.GtE(),
}


class Ast2AstTranslator:
    """Translates C99 pycparser FuncDef -> Python ast.FunctionDef using try/except for gotos."""

    def __init__(self) -> None:
        self.unsupported: collections.Counter[str] = collections.Counter()
        self.goto_exceptions: set[str] = set()

    def _exc_name(self, label: str) -> str:
        name = f"_Goto_{label}"
        self.goto_exceptions.add(name)
        return name

    def translate_module(self, file_ast: c_ast.FileAST) -> tuple[ast.Module, dict[str, Any]]:
        body: list[ast.stmt] = []
        ok_funcs = 0
        fallback_funcs = 0
        failed_funcs: list[tuple[str, str]] = []

        fn_defs: list[ast.FunctionDef] = []
        for ext in file_ast.ext:
            if not isinstance(ext, c_ast.FuncDef):
                continue
            ginfo = analyze_goto_graph(ext)
            if ginfo["kind"] == "into_block":
                fallback_funcs += 1
                continue
            try:
                py_fn = self.translate_func(ext, ginfo)
                fn_defs.append(py_fn)
                ok_funcs += 1
            except Exception as e:
                failed_funcs.append((ext.decl.name, str(e)))

        # Emit exception classes for goto labels
        for exc in sorted(self.goto_exceptions):
            body.append(
                ast.ClassDef(
                    name=exc,
                    bases=[ast.Name(id="Exception", ctx=ast.Load())],
                    keywords=[],
                    body=[ast.Pass()],
                    decorator_list=[],
                )
            )
        body.extend(fn_defs)
        mod = ast.Module(body=body, type_ignores=[])
        ast.fix_missing_locations(mod)
        return mod, {
            "ok_funcs": ok_funcs,
            "fallback_into_block": fallback_funcs,
            "failed_funcs": failed_funcs,
            "unsupported_nodes": dict(self.unsupported.most_common(20)),
        }

    def translate_func(self, fn: c_ast.FuncDef, ginfo: dict[str, Any]) -> ast.FunctionDef:
        params: list[ast.arg] = []
        ftype = fn.decl.type
        if isinstance(ftype, c_ast.FuncDecl) and ftype.args:
            for p in ftype.args.params:
                if isinstance(p, c_ast.EllipsisParam):
                    continue
                if isinstance(p, c_ast.Decl) and p.name:
                    params.append(ast.arg(arg=p.name))
        self._label_modes = ginfo["label_modes"]
        stmts = self._tr_block_items(fn.body.block_items or [])
        if not stmts:
            stmts = [ast.Pass()]
        return ast.FunctionDef(
            name=fn.decl.name,
            args=ast.arguments(posonlyargs=[], args=params, kwonlyargs=[], kw_defaults=[], defaults=[]),
            body=stmts,
            decorator_list=[],
        )

    def _tr_block_items(self, items: list[c_ast.Node]) -> list[ast.stmt]:
        """Lower a sequence of C statements, wrapping forward/backward goto labels in try/except."""
        # Find labels directly in this block that are targeted by gotos
        out: list[ast.stmt] = []
        i = 0
        n = len(items)
        while i < n:
            item = items[i]
            if isinstance(item, c_ast.Label):
                lname = item.name
                modes = self._label_modes.get(lname, [])
                # Forward goto targeting lname: wrap ALL previously emitted statements in this block
                # inside `try: <prev> except _Goto_lname: pass`!
                if "fwd" in modes and out:
                    out = [
                        ast.Try(
                            body=out,
                            handlers=[
                                ast.ExceptHandler(
                                    type=ast.Name(id=self._exc_name(lname), ctx=ast.Load()),
                                    name=None,
                                    body=[ast.Pass()],
                                )
                            ],
                            orelse=[],
                            finalbody=[],
                        )
                    ]
                # Backward goto targeting lname: wrap from here to end of block in
                # `while True: try: <rest>; break except _Goto_lname: continue`!
                if "bwd" in modes:
                    rest = [item.stmt] + items[i + 1 :]
                    rest_stmts = self._tr_block_items(rest)
                    rest_stmts.append(ast.Break())
                    out.append(
                        ast.While(
                            test=ast.Constant(value=True),
                            body=[
                                ast.Try(
                                    body=rest_stmts,
                                    handlers=[
                                        ast.ExceptHandler(
                                            type=ast.Name(id=self._exc_name(lname), ctx=ast.Load()),
                                            name=None,
                                            body=[ast.Continue()],
                                        )
                                    ],
                                    orelse=[],
                                    finalbody=[],
                                )
                            ],
                            orelse=[],
                        )
                    )
                    return out
                out.extend(self._tr_stmt(item.stmt))
                i += 1
                continue

            out.extend(self._tr_stmt(item))
            i += 1
        return out

    def _tr_stmt(self, node: c_ast.Node | None) -> list[ast.stmt]:
        if node is None or isinstance(node, c_ast.EmptyStatement):
            return []
        if isinstance(node, c_ast.Compound):
            return self._tr_block_items(node.block_items or [])
        if isinstance(node, c_ast.Label):
            return self._tr_block_items([node])
        if isinstance(node, c_ast.Goto):
            return [ast.Raise(exc=ast.Name(id=self._exc_name(node.name), ctx=ast.Load()), cause=None)]
        if isinstance(node, c_ast.Return):
            return [ast.Return(value=self._tr_expr(node.expr) if node.expr else None)]
        if isinstance(node, c_ast.Break):
            return [ast.Break()]
        if isinstance(node, c_ast.Continue):
            return [ast.Continue()]
        if isinstance(node, c_ast.Decl):
            if not node.name:
                return []
            val = self._tr_expr(node.init) if node.init else ast.Constant(value=0)
            return [ast.Assign(targets=[ast.Name(id=node.name, ctx=ast.Store())], value=val)]
        if isinstance(node, c_ast.If):
            body = self._tr_stmt(node.iftrue) or [ast.Pass()]
            orelse = self._tr_stmt(node.iffalse) if node.iffalse else []
            return [ast.If(test=self._tr_expr(node.cond), body=body, orelse=orelse)]
        if isinstance(node, c_ast.While):
            body = self._tr_stmt(node.stmt) or [ast.Pass()]
            return [ast.While(test=self._tr_expr(node.cond), body=body, orelse=[])]
        if isinstance(node, c_ast.DoWhile):
            body = self._tr_stmt(node.stmt) or [ast.Pass()]
            body.append(
                ast.If(
                    test=ast.UnaryOp(op=ast.Not(), operand=self._tr_expr(node.cond)),
                    body=[ast.Break()],
                    orelse=[],
                )
            )
            return [ast.While(test=ast.Constant(value=True), body=body, orelse=[])]
        if isinstance(node, c_ast.For):
            stmts: list[ast.stmt] = []
            if node.init:
                if isinstance(node.init, c_ast.DeclList):
                    for d in node.init.decls:
                        stmts.extend(self._tr_stmt(d))
                else:
                    stmts.extend(self._tr_stmt(node.init))
            body = self._tr_stmt(node.stmt) or [ast.Pass()]
            if node.next:
                body.extend(self._tr_stmt(node.next))
            test = self._tr_expr(node.cond) if node.cond else ast.Constant(value=True)
            stmts.append(ast.While(test=test, body=body, orelse=[]))
            return stmts
        if isinstance(node, c_ast.Switch):
            self.unsupported["Switch"] += 1
            # Emit placeholder if/elif chain for structural completeness
            return [ast.Expr(value=self._tr_expr(node.cond))]
        if isinstance(node, c_ast.Assignment):
            return [ast.Expr(value=self._tr_expr(node))]
        return [ast.Expr(value=self._tr_expr(node))]

    def _tr_expr(self, node: c_ast.Node | None) -> ast.expr:
        if node is None:
            return ast.Constant(value=None)
        if isinstance(node, c_ast.Constant):
            if node.type == "string":
                return ast.Constant(value=node.value)
            if node.type == "char":
                return ast.Constant(value=node.value)
            raw = node.value.rstrip("uUlLfF")
            try:
                if "int" in node.type:
                    return ast.Constant(value=int(raw, 0))
                return ast.Constant(value=float(raw))
            except ValueError:
                return ast.Constant(value=0)
        if isinstance(node, c_ast.ID):
            return ast.Name(id=node.name, ctx=ast.Load())
        if isinstance(node, c_ast.BinaryOp):
            if node.op in _BINOP_MAP:
                return ast.BinOp(left=self._tr_expr(node.left), op=_BINOP_MAP[node.op], right=self._tr_expr(node.right))
            if node.op in _CMP_MAP:
                return ast.Compare(left=self._tr_expr(node.left), ops=[_CMP_MAP[node.op]], comparators=[self._tr_expr(node.right)])
            if node.op == "&&":
                return ast.BoolOp(op=ast.And(), values=[self._tr_expr(node.left), self._tr_expr(node.right)])
            if node.op == "||":
                return ast.BoolOp(op=ast.Or(), values=[self._tr_expr(node.left), self._tr_expr(node.right)])
        if isinstance(node, c_ast.UnaryOp):
            if node.op == "!":
                return ast.UnaryOp(op=ast.Not(), operand=self._tr_expr(node.expr))
            if node.op == "-":
                return ast.UnaryOp(op=ast.USub(), operand=self._tr_expr(node.expr))
            if node.op == "~":
                return ast.UnaryOp(op=ast.Invert(), operand=self._tr_expr(node.expr))
            if node.op == "+":
                return ast.UnaryOp(op=ast.UAdd(), operand=self._tr_expr(node.expr))
            self.unsupported[f"UnaryOp({node.op})"] += 1
            return ast.Call(func=ast.Name(id=f"_c_unary_{abs(hash(node.op))%997}", ctx=ast.Load()), args=[self._tr_expr(node.expr)], keywords=[])
        if isinstance(node, c_ast.TernaryOp):
            return ast.IfExp(test=self._tr_expr(node.cond), body=self._tr_expr(node.iftrue), orelse=self._tr_expr(node.iffalse))
        if isinstance(node, c_ast.FuncCall):
            args = [self._tr_expr(a) for a in (node.args.exprs if node.args else [])]
            return ast.Call(func=self._tr_expr(node.name), args=args, keywords=[])
        if isinstance(node, c_ast.ArrayRef):
            return ast.Subscript(value=self._tr_expr(node.name), slice=self._tr_expr(node.subscript), ctx=ast.Load())
        if isinstance(node, c_ast.StructRef):
            fname = node.field.name if isinstance(node.field, c_ast.ID) else "_f"
            return ast.Attribute(value=self._tr_expr(node.name), attr=fname, ctx=ast.Load())
        if isinstance(node, c_ast.Cast):
            return self._tr_expr(node.expr)
        if isinstance(node, c_ast.Assignment):
            self.unsupported[f"ExprAssign({node.op})"] += 1
            return ast.Call(
                func=ast.Name(id="_c_assign", ctx=ast.Load()),
                args=[self._tr_expr(node.lvalue), self._tr_expr(node.rvalue)],
                keywords=[],
            )
        if isinstance(node, c_ast.ExprList):
            return ast.Tuple(elts=[self._tr_expr(e) for e in node.exprs], ctx=ast.Load())
        if isinstance(node, c_ast.InitList):
            return ast.List(elts=[self._tr_expr(e) for e in node.exprs], ctx=ast.Load())
        self.unsupported[type(node).__name__] += 1
        return ast.Constant(value=0)


def main() -> None:
    root = pathlib.Path(__file__).resolve().parents[2]
    tinycc_dir = root / "tinycc"
    libpy_inc = root / "libpy_repo" / "libpy" / "include"
    pcc_inc = root / "pcc" / "arch" / "python" / "include"

    pp_text = preprocess_tcc(tinycc_dir, libpy_inc, pcc_inc)
    pp_path = pathlib.Path("/tmp/tinycc_ast_input.c")
    pp_path.write_text(pp_text)

    file_ast = pycparser.CParser().parse(pp_text, filename="tcc_pp.c")

    # 1. Goto-graph classification
    buckets: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
    tot_fwd = tot_bwd = tot_into = 0
    for ext in file_ast.ext:
        if isinstance(ext, c_ast.FuncDef):
            info = analyze_goto_graph(ext)
            buckets[info["kind"]].append((ext.decl.name, info))
            tot_fwd += info["fwd"]
            tot_bwd += info["bwd"]
            tot_into += info["into"]

    total_fn = sum(len(v) for v in buckets.values())
    print(f"=== TINYCC AST-TO-AST REPORT (branch ast2ast) ===")
    print(f"Preprocessed C: {len(pp_text):,} bytes, {pp_text.count(chr(10)):,} lines")
    print(f"Total FuncDefs: {total_fn}")
    print(f"  0 goto (clean AST)                  : {len(buckets['clean']):3d} ({100*len(buckets['clean'])/total_fn:5.1f}%)")
    print(f"  Forward-only (pure try/except)      : {len(buckets['forward_try']):3d} ({100*len(buckets['forward_try'])/total_fn:5.1f}%)")
    print(f"  Backward/mixed (while+try/except)   : {len(buckets['backward_try']):3d} ({100*len(buckets['backward_try'])/total_fn:5.1f}%)")
    print(f"  Jump-into-block (needs pc-fallback) : {len(buckets['into_block']):3d} ({100*len(buckets['into_block'])/total_fn:5.1f}%)")
    print(f"Total goto edges: fwd={tot_fwd}, bwd={tot_bwd}, into_block={tot_into}")

    print("\nFunctions with jump-into-block (irreducible for pure try/except):")
    for name, info in buckets["into_block"]:
        print(f"  - {name:28s} (fwd={info['fwd']}, bwd={info['bwd']}, into={info['into']}, labels={info['into_labels']})")

    # 2. Semantic blockers across all 567 functions
    blockers = collect_semantic_blockers(file_ast)
    print("\nSemantic C constructs across functions (count of functions using each):")
    for k, fns in sorted(blockers.items(), key=lambda kv: -len(kv[1])):
        print(f"  - {k:30s}: {len(fns):3d} / {total_fn}")

    # 3. Run Python AST emission + verify valid Python bytecode via compile()
    tr = Ast2AstTranslator()
    py_mod, stats = tr.translate_module(file_ast)
    py_src = ast.unparse(py_mod)
    compile(py_mod, "<tinycc_ast2ast>", "exec")
    out_py = pathlib.Path("/tmp/tinycc_ast2ast_out.py")
    out_py.write_text(py_src)
    print(f"\nPython AST emission & bytecode compile(): OK!")
    print(f"  Translated to structured Python AST : {stats['ok_funcs']} / {total_fn} functions")
    print(f"  Deferred to pc-fallback (into_block): {stats['fallback_into_block']} functions")
    print(f"  Hard AST failures                   : {len(stats['failed_funcs'])}")
    print(f"  Generated Python size               : {len(py_src):,} bytes ({py_src.count(chr(10)):,} lines)")
    print(f"  Goto exception classes created      : {len(tr.goto_exceptions)}")
    print("\nTop C constructs needing semantic lowering in AST-to-AST:")
    for k, cnt in list(stats["unsupported_nodes"].items())[:12]:
        print(f"  - {k:24s}: {cnt:4d} occurrences")


if __name__ == "__main__":
    main()
