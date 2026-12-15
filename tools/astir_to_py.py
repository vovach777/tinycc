#!/usr/bin/env python3
"""
Materialize TinyCC Semantic Block AST-IR (TCC_ASTIR=1) directly into clean Python `ast`.

Zero `while True: if pc == ...` dispatchers for structured C (`if/else`, `while`, `for`, `do`, `break`, `continue`, `return`).
Uses exact C types from the IR (`i8/u8/i16/u16/i32/u32/i64/u64/f32/f64/ptr/void`).
"""
from __future__ import annotations

import ast
import dataclasses
import struct
import sys
from typing import Any


# PCC IR opcodes (matching tinycc/pccir-gen.c)
OP_NAME = 2
OP_ICON = 4
OP_REG = 6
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
OP_CALL = 41
OP_UCALL = 42
OP_CM = 48
OP_ASSIGN = 49
OP_GOTO = 54
OP_FUNARG = 57
OP_ADDROF = 58

LEAF_OPS = {OP_NAME, OP_ICON, OP_REG, OP_TEMP}
UNARY_OPS = {OP_COMPL, OP_UMUL, OP_UMINUS, OP_SCONV, OP_UCALL, OP_GOTO, OP_FUNARG, OP_ADDROF}

# PCC type codes -> Python-friendly type tags
def ty_name(ty: int) -> str:
    if ty & 0x20:
        return "ptr"
    return {
        0: "void", 1: "bool", 2: "i8", 3: "u8", 4: "i16", 5: "u16",
        6: "i32", 7: "u32", 8: "i64", 9: "u64", 10: "i64", 11: "u64",
        12: "f32", 13: "f64", 14: "f64",
    }.get(ty, "i64")


def is_float_ty(t: str) -> bool:
    return t in ("f32", "f64")


@dataclasses.dataclass
class IRNode:
    op: int
    ty: str
    val: int = 0
    rval: int = 0
    name: str = ""
    left: IRNode | None = None
    right: IRNode | None = None


@dataclasses.dataclass
class FuncIR:
    name: str
    ret_ty: str
    params: list[tuple[str, str]]  # [(p4, 'i32'), ...]
    items: list[tuple[str, Any]]   # [('mark', tag) | ('tree', IRNode)]


def parse_octal_byte(tok: str) -> int:
    tok = tok.strip()
    if tok.startswith("0") and len(tok) > 1:
        return int(tok, 8)
    # pccir-gen.c emits octal for bytes >= 128 without leading 0? Check: "%o" -> octal!
    return int(tok, 8) if all(c in "01234567" for c in tok) and len(tok) > 1 and tok[0] in "123" else int(tok, 10)


def parse_astir(text: str) -> tuple[dict[str, bytes], list[FuncIR]]:
    lines = text.splitlines()
    data_labels: dict[str, bytes] = {}
    funcs: list[FuncIR] = []
    cur_fn: FuncIR | None = None
    cur_data_lbl: str | None = None
    i = 0
    n = len(lines)

    def read_tree() -> IRNode:
        nonlocal i
        parts = lines[i].split()
        i += 1
        op = int(parts[1])
        ty = ty_name(int(parts[2]))
        node = IRNode(op=op, ty=ty)
        if op in LEAF_OPS:
            if len(parts) >= 5:
                try:
                    node.val = int(parts[4])
                except ValueError:
                    node.name = parts[4]
                if op in (OP_REG, OP_TEMP) and len(parts) >= 6:
                    node.rval = int(parts[5])
                elif op in (OP_ICON, OP_NAME) and len(parts) >= 6:
                    node.name = parts[5]
            return node
        if op in UNARY_OPS:
            node.left = read_tree()
            return node
        node.left = read_tree()
        node.right = read_tree()
        return node

    while i < n:
        ln = lines[i].strip()
        if not ln:
            i += 1
            continue
        if ln.endswith(":") and not ln.startswith(("\"", "!", "$", "^", "%")):
            cur_data_lbl = ln[:-1]
            data_labels.setdefault(cur_data_lbl, b"")
            i += 1
            continue
        if ln.startswith(".byte ") and cur_data_lbl is not None:
            raw = ln[6:].split(",")
            # pccir-gen.c prints bytes with %o when >= 0x80? Actually let's check: 340 octal = 224, 77 octal = 63 -> 0x3fe0... = 0.5!
            b = bytes(int(x.strip(), 8) for x in raw if x.strip())
            data_labels[cur_data_lbl] += b
            i += 1
            continue
        if ln.startswith("! "):
            parts = ln.split()
            fname = parts[-1]
            cur_fn = FuncIR(name=fname, ret_ty="i32", params=[], items=[])
            funcs.append(cur_fn)
            cur_data_lbl = None
            i += 1
            continue
        if ln.startswith("$ @ast_func ") and cur_fn is not None:
            parts = ln.split()
            cur_fn.ret_ty = parts[3]
            i += 1
            continue
        if ln.startswith("$ @ast_param ") and cur_fn is not None:
            parts = ln.split()
            cur_fn.params.append((parts[3], parts[4]))
            i += 1
            continue
        if ln.startswith("$ @ast ") and cur_fn is not None:
            cur_fn.items.append(("mark", ln[7:].strip()))
            i += 1
            continue
        if ln.startswith("\" ") and cur_fn is not None:
            tree = read_tree()
            cur_fn.items.append(("tree", tree))
            continue
        if ln.startswith("% "):
            cur_fn = None
            i += 1
            continue
        i += 1

    return data_labels, funcs


# --- Semantic IR -> Python AST ---

_INVERT_CMP = {
    OP_EQ: ast.NotEq(),
    OP_NE: ast.Eq(),
    OP_LT: ast.GtE(),
    OP_LE: ast.Gt(),
    OP_GT: ast.LtE(),
    OP_GE: ast.Lt(),
    OP_ULT: ast.GtE(),
    OP_ULE: ast.Gt(),
    OP_UGT: ast.LtE(),
    OP_UGE: ast.Lt(),
}

_DIRECT_CMP = {
    OP_EQ: ast.Eq(),
    OP_NE: ast.NotEq(),
    OP_LT: ast.Lt(),
    OP_LE: ast.LtE(),
    OP_GT: ast.Gt(),
    OP_GE: ast.GtE(),
    OP_ULT: ast.Lt(),
    OP_ULE: ast.LtE(),
    OP_UGT: ast.Gt(),
    OP_UGE: ast.GtE(),
}

_ARITH_OP = {
    OP_PLUS: ast.Add(),
    OP_MINUS: ast.Sub(),
    OP_MUL: ast.Mult(),
    OP_AND: ast.BitAnd(),
    OP_OR: ast.BitOr(),
    OP_ER: ast.BitXor(),
    OP_LS: ast.LShift(),
    OP_RS: ast.RShift(),
}


class PyAstEmitter:
    def __init__(self, data_labels: dict[str, bytes]) -> None:
        self.data_labels = data_labels

    def _wrap_ty(self, expr: ast.expr, ty: str) -> ast.expr:
        if ty == "i32":
            return ast.Call(func=ast.Name(id="_i32", ctx=ast.Load()), args=[expr], keywords=[])
        if ty == "u32":
            return ast.BinOp(left=expr, op=ast.BitAnd(), right=ast.Constant(value=0xFFFFFFFF))
        if ty == "i64":
            return ast.Call(func=ast.Name(id="_i64", ctx=ast.Load()), args=[expr], keywords=[])
        if ty == "u64":
            return ast.BinOp(left=expr, op=ast.BitAnd(), right=ast.Constant(value=0xFFFFFFFFFFFFFFFF))
        if ty == "f32":
            return ast.Call(func=ast.Name(id="_f32", ctx=ast.Load()), args=[expr], keywords=[])
        return expr

    def _slot_name(self, addr: IRNode) -> str | None:
        """Recognize fp + off (param p<off>) or fp - off (local l<off>)."""
        if addr.op == OP_PLUS and addr.left and addr.left.op == OP_REG and addr.left.rval == 5 and addr.right and addr.right.op == OP_ICON:
            return f"p{addr.right.val}"
        if addr.op == OP_MINUS and addr.left and addr.left.op == OP_REG and addr.left.rval == 5 and addr.right and addr.right.op == OP_ICON:
            return f"l{addr.right.val}"
        return None

    def _expr(self, n: IRNode) -> ast.expr:
        if n.op == OP_TEMP:
            return ast.Name(id=f"t{n.rval}", ctx=ast.Load())
        if n.op == OP_NAME:
            if n.name in self.data_labels:
                raw = self.data_labels[n.name]
                if n.ty == "f64" and len(raw) >= 8:
                    return ast.Constant(value=struct.unpack("<d", raw[:8])[0])
                if n.ty == "f32" and len(raw) >= 4:
                    return ast.Constant(value=struct.unpack("<f", raw[:4])[0])
            return ast.Name(id=n.name, ctx=ast.Load())
        if n.op == OP_ICON:
            if n.name:
                # Constant data label (e.g. L_0 for double/float literal!)
                if n.name in self.data_labels:
                    raw = self.data_labels[n.name]
                    if n.ty == "f64" and len(raw) >= 8:
                        return ast.Constant(value=struct.unpack("<d", raw[:8])[0])
                    if n.ty == "f32" and len(raw) >= 4:
                        return ast.Constant(value=struct.unpack("<f", raw[:4])[0])
                return ast.Name(id=n.name, ctx=ast.Load())
            return ast.Constant(value=n.val)
        if n.op == OP_UMUL and n.left:
            # Check for float/double constant load from data label!
            if n.left.op == OP_ICON and n.left.name in self.data_labels:
                raw = self.data_labels[n.left.name]
                if n.ty == "f64" and len(raw) >= 8:
                    return ast.Constant(value=struct.unpack("<d", raw[:8])[0])
                if n.ty == "f32" and len(raw) >= 4:
                    return ast.Constant(value=struct.unpack("<f", raw[:4])[0])
            slot = self._slot_name(n.left)
            if slot:
                return ast.Name(id=slot, ctx=ast.Load())
        if n.op == OP_SCONV and n.left:
            inner = self._expr(n.left)
            if is_float_ty(n.ty):
                return ast.Call(func=ast.Name(id="float", ctx=ast.Load()), args=[inner], keywords=[])
            if is_float_ty(n.left.ty):
                return self._wrap_ty(ast.Call(func=ast.Name(id="int", ctx=ast.Load()), args=[inner], keywords=[]), n.ty)
            return self._wrap_ty(inner, n.ty)
        if n.op == OP_UMINUS and n.left:
            return ast.UnaryOp(op=ast.USub(), operand=self._expr(n.left))
        if n.op == OP_COMPL and n.left:
            return ast.UnaryOp(op=ast.Invert(), operand=self._expr(n.left))
        if n.op in _ARITH_OP and n.left and n.right:
            expr = ast.BinOp(left=self._expr(n.left), op=_ARITH_OP[n.op], right=self._expr(n.right))
            return expr if is_float_ty(n.ty) else self._wrap_ty(expr, n.ty)
        if n.op == OP_DIV and n.left and n.right:
            if is_float_ty(n.ty):
                return ast.BinOp(left=self._expr(n.left), op=ast.Div(), right=self._expr(n.right))
            return ast.Call(func=ast.Name(id="_cdiv", ctx=ast.Load()), args=[self._expr(n.left), self._expr(n.right)], keywords=[])
        if n.op == OP_MOD and n.left and n.right:
            return ast.Call(func=ast.Name(id="_cmod", ctx=ast.Load()), args=[self._expr(n.left), self._expr(n.right)], keywords=[])
        if n.op in (OP_CALL, OP_UCALL) and n.left:
            fn_expr = self._expr(n.left)
            args: list[ast.expr] = []
            if n.op == OP_CALL and n.right:
                self._collect_args(n.right, args)
            return ast.Call(func=fn_expr, args=args, keywords=[])
        return ast.Constant(value=0)

    def _collect_args(self, n: IRNode, out: list[ast.expr]) -> None:
        if n.op == OP_CM and n.left and n.right:
            self._collect_args(n.left, out)
            self._collect_args(n.right, out)
        elif n.op == OP_FUNARG and n.left:
            out.append(self._expr(n.left))
        else:
            out.append(self._expr(n))

    def _cbranch_cond(self, n: IRNode, invert: bool) -> ast.expr:
        assert n.op == OP_CBRANCH and n.left
        c = n.left
        cmap = _INVERT_CMP if invert else _DIRECT_CMP
        if c.op in cmap and c.left and c.right:
            return ast.Compare(left=self._expr(c.left), ops=[cmap[c.op]], comparators=[self._expr(c.right)])
        e = self._expr(c)
        return ast.UnaryOp(op=ast.Not(), operand=e) if invert else e

    def _stmt_from_tree(self, t: IRNode) -> ast.stmt | None:
        if t.op in (OP_GOTO, OP_CBRANCH):
            return None
        if t.op == OP_ASSIGN and t.left and t.right:
            if t.left.op == OP_REG:
                return None  # epilog return reg handled by RETURN_VAL
            if t.left.op == OP_TEMP:
                return ast.Assign(
                    targets=[ast.Name(id=f"t{t.left.rval}", ctx=ast.Store())],
                    value=self._expr(t.right),
                )
            if t.left.op == OP_UMUL and t.left.left:
                slot = self._slot_name(t.left.left)
                if slot:
                    return ast.Assign(
                        targets=[ast.Name(id=slot, ctx=ast.Store())],
                        value=self._expr(t.right),
                    )
        return ast.Expr(value=self._expr(t))

    def emit_func(self, fn: FuncIR) -> ast.FunctionDef:
        items = fn.items
        idx = 0
        n = len(items)
        ret_var = "t17" if is_float_ty(fn.ret_ty) else "t1"

        def parse_block(stop_marks: set[str], for_step: list[ast.stmt] | None = None) -> tuple[list[ast.stmt], str | None]:
            nonlocal idx
            out: list[ast.stmt] = []
            while idx < n:
                kind, payload = items[idx]
                if kind == "mark":
                    if payload in stop_marks:
                        idx += 1
                        return out, payload
                    idx += 1
                    if payload == "IF_COND":
                        cond_setup, cond_expr = parse_cond("IF_THEN", invert=True)
                        out.extend(cond_setup)
                        then_body, end_m = parse_block({"IF_ELSE", "IF_END"}, for_step=for_step)
                        else_body: list[ast.stmt] = []
                        if end_m == "IF_ELSE":
                            else_body, _ = parse_block({"IF_END"}, for_step=for_step)
                        out.append(ast.If(test=cond_expr, body=then_body or [ast.Pass()], orelse=else_body))
                    elif payload == "WHILE_COND":
                        cond_setup, cond_expr = parse_cond("WHILE_BODY", invert=True)
                        body, _ = parse_block({"WHILE_END"}, for_step=None)
                        loop_body = cond_setup + [
                            ast.If(test=ast.UnaryOp(op=ast.Not(), operand=cond_expr), body=[ast.Break()], orelse=[])
                        ] + body
                        out.append(ast.While(test=ast.Constant(value=True), body=loop_body, orelse=[]))
                    elif payload == "FOR_COND":
                        cond_setup, cond_expr = parse_cond("FOR_STEP", invert=True)
                        step_stmts, _ = parse_block({"FOR_BODY"}, for_step=None)
                        body, _ = parse_block({"FOR_END"}, for_step=step_stmts)
                        loop_body = cond_setup + [
                            ast.If(test=ast.UnaryOp(op=ast.Not(), operand=cond_expr), body=[ast.Break()], orelse=[])
                        ] + body + step_stmts
                        out.append(ast.While(test=ast.Constant(value=True), body=loop_body, orelse=[]))
                    elif payload == "DO_BEGIN":
                        body, _ = parse_block({"DO_COND"}, for_step=None)
                        cond_setup, cond_expr = parse_cond("DO_END", invert=False)
                        loop_body = body + cond_setup + [
                            ast.If(test=ast.UnaryOp(op=ast.Not(), operand=cond_expr), body=[ast.Break()], orelse=[])
                        ]
                        out.append(ast.While(test=ast.Constant(value=True), body=loop_body, orelse=[]))
                    elif payload == "BREAK":
                        out.append(ast.Break())
                    elif payload == "CONTINUE":
                        if for_step:
                            out.extend(for_step)
                        out.append(ast.Continue())
                    elif payload == "RETURN_VAL":
                        out.append(ast.Return(value=ast.Name(id=ret_var, ctx=ast.Load())))
                    elif payload == "RETURN_VOID":
                        out.append(ast.Return(value=None))
                else:
                    idx += 1
                    st = self._stmt_from_tree(payload)
                    if st is not None:
                        out.append(st)
            return out, None

        def parse_cond(stop_mark: str, invert: bool) -> tuple[list[ast.stmt], ast.expr]:
            nonlocal idx
            setup: list[ast.stmt] = []
            cond: ast.expr = ast.Constant(value=True)
            while idx < n:
                kind, payload = items[idx]
                idx += 1
                if kind == "mark" and payload == stop_mark:
                    return setup, cond
                if kind == "tree":
                    if payload.op == OP_CBRANCH:
                        cond = self._cbranch_cond(payload, invert=invert)
                    else:
                        st = self._stmt_from_tree(payload)
                        if st is not None:
                            setup.append(st)
            return setup, cond

        body, _ = parse_block(set())
        if not body:
            body = [ast.Pass()]

        py_args = [ast.arg(arg=pname) for pname, _ in fn.params]
        return ast.FunctionDef(
            name=fn.name,
            args=ast.arguments(posonlyargs=[], args=py_args, kwonlyargs=[], kw_defaults=[], defaults=[]),
            body=body,
            decorator_list=[],
        )

    def emit_module(self, funcs: list[FuncIR]) -> ast.Module:
        prelude = ast.parse(
            "import sys as _sys, struct as _struct\n"
            "def _i32(x): x &= 0xffffffff; return x - 0x100000000 if x & 0x80000000 else x\n"
            "def _i64(x): x &= 0xffffffffffffffff; return x - 0x10000000000000000 if x & 0x8000000000000000 else x\n"
            "def _f32(x): return _struct.unpack('<f', _struct.pack('<f', x))[0]\n"
            "def _cdiv(a, b): q = abs(a) // abs(b); return -q if (a < 0) != (b < 0) else q\n"
            "def _cmod(a, b): return a - _cdiv(a, b) * b\n"
        ).body
        fn_defs = [self.emit_func(f) for f in funcs]
        epilog = ast.parse(
            "if __name__ == '__main__':\n"
            "    _sys.exit(_main() & 0xff)\n"
        ).body
        mod = ast.Module(body=prelude + fn_defs + epilog, type_ignores=[])
        ast.fix_missing_locations(mod)
        return mod


def main() -> None:
    src = open(sys.argv[1]).read() if len(sys.argv) > 1 else sys.stdin.read()
    data_labels, funcs = parse_astir(src)
    mod = PyAstEmitter(data_labels).emit_module(funcs)
    py_src = ast.unparse(mod)
    if len(sys.argv) > 2:
        open(sys.argv[2], "w").write(py_src + "\n")
    else:
        print(py_src)


if __name__ == "__main__":
    main()
