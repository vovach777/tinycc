#!/usr/bin/env python3
"""Regression tests for ASTIR nested-label goto lowering (BUGREPORT v1)."""

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import elf_run
import pccir_to_py

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASTIR_TCC = os.path.join(ROOT, "astir-tcc")
PCCIR_TCC = os.path.join(ROOT, "pccir-tcc")
PCCIR_TO_PY = os.path.join(ROOT, "tools", "pccir_to_py.py")
ELF_RUN = os.path.join(ROOT, "tools", "elf_run.py")
PY = sys.executable


def compile_and_run_all(c_src, name):
    with tempfile.TemporaryDirectory() as d:
        cpath = os.path.join(d, f"{name}.c")
        with open(cpath, "w") as f:
            f.write(c_src)

        # 1. gcc reference
        gcc_bin = os.path.join(d, f"{name}.gcc")
        r = subprocess.run(["gcc", "-O0", cpath, "-o", gcc_bin], capture_output=True, text=True)
        assert r.returncode == 0, f"{name}: gcc compile failed:\n{r.stderr}"
        gcc_rc = subprocess.run([gcc_bin], capture_output=True).returncode

        # 2. ASTIR
        astir_elf = os.path.join(d, f"{name}.astir.elf")
        r = subprocess.run([ASTIR_TCC, "-nostdlib", cpath, "-o", astir_elf], capture_output=True, text=True)
        assert r.returncode == 0, f"{name}: astir-tcc compile failed:\n{r.stderr}"
        raw = open(astir_elf, "rb").read()
        pycode = elf_run.read_elf64_sections(raw)[".pycode"].decode("utf-8")
        r_run = subprocess.run([PY, ELF_RUN, astir_elf], capture_output=True, text=True)
        astir_rc = r_run.returncode
        assert astir_rc == gcc_rc, (
            f"{name}: ASTIR rc={astir_rc} != gcc rc={gcc_rc}\nstderr:\n{r_run.stderr}\npycode:\n{pycode}"
        )

        # 3. PCCIR
        pccir_o = os.path.join(d, f"{name}.pccir.o")
        pccir_py = os.path.join(d, f"{name}.pccir.py")
        r = subprocess.run([PCCIR_TCC, "-c", cpath, "-o", pccir_o], capture_output=True, text=True)
        assert r.returncode == 0, f"{name}: pccir-tcc compile failed:\n{r.stderr}"
        with open(pccir_py, "w") as pf:
            pf.write(pccir_to_py.materialize_file(pccir_o))
        env = os.environ.copy()
        env["PYTHONPATH"] = os.path.join(ROOT, "tools")
        r_pcc = subprocess.run([PY, pccir_py], capture_output=True, text=True, env=env)
        pccir_rc = r_pcc.returncode
        assert pccir_rc == gcc_rc, f"{name}: PCCIR rc={pccir_rc} != gcc rc={gcc_rc}\n{r_pcc.stderr}"

        return gcc_rc, pycode


def expect_astir_error(c_src, name, substr):
    with tempfile.TemporaryDirectory() as d:
        cpath = os.path.join(d, f"{name}.c")
        out = os.path.join(d, f"{name}.elf")
        with open(cpath, "w") as f:
            f.write(c_src)
        r = subprocess.run([ASTIR_TCC, "-nostdlib", cpath, "-o", out], capture_output=True, text=True)
        assert r.returncode != 0, f"{name}: expected compile error, got rc=0"
        assert substr in r.stderr, f"{name}: expected '{substr}' in stderr, got:\n{r.stderr}"


def test_minimal_bugreport():
    src = """
int f(int n) {
    int s = 0;
    if (n > 0) {
        int i = 0;
    again:
        s += i;
        if (++i < n) goto again;
    }
    return s;
}
int main(void) { return f(5); }
"""
    rc, pycode = compile_and_run_all(src, "minimal_bugreport")
    assert rc == 10, f"expected 10, got {rc}"
    assert "try:" not in pycode, f"unexpected try: in pycode:\n{pycode}"
    assert "except " not in pycode, f"unexpected except in pycode:\n{pycode}"
    assert "raise " not in pycode, f"unexpected raise in pycode:\n{pycode}"
    assert "while True:" in pycode and "continue" in pycode, f"expected while True + continue:\n{pycode}"
    print("  PASS minimal_bugreport (rc=10, no try/except)")


def test_same_block_and_nested_if():
    src = """
int bwd_top(int n) {
    int s = 0, i = 0;
top_again:
    s += i;
    if (++i < n) goto top_again;
    return s;
}

int fwd_nested_if(int x) {
    int r = 1;
    if (x > 0) {
        if (x == 2) {
            r = 20;
            goto done;
        }
        if (x == 3) {
            if (r == 1) {
                r = 30;
                goto done;
            }
        }
        r = 5;
    done:
        r += 7;
    } else {
        if (x == -1) goto neg_done;
        r = 100;
    neg_done:
        r += 2;
    }
    return r;
}

int both_fwd_and_bwd(int n) {
    int s = 0;
    if (n > 0) {
        int i = 0;
        if (n == 1) goto mid;
        s += 10;
    mid:
        s += i;
        if (++i < n) goto mid;
    }
    return s;
}

int main(void) {
    int a = bwd_top(5);          /* 10 */
    int b = fwd_nested_if(2);    /* 27 */
    int c = fwd_nested_if(3);    /* 37 */
    int d = fwd_nested_if(4);    /* 12 */
    int e = fwd_nested_if(-1);   /* 3 */
    int g = both_fwd_and_bwd(1); /* 0 */
    int h = both_fwd_and_bwd(4); /* 16 */
    return (a + b + c + d + e + g + h) & 255;
}
"""
    rc, pycode = compile_and_run_all(src, "same_block_and_nested_if")
    assert "try:" not in pycode, f"unexpected try: in pycode:\n{pycode}"
    assert "except " not in pycode, f"unexpected except in pycode:\n{pycode}"
    assert "raise " not in pycode, f"unexpected raise in pycode:\n{pycode}"
    print(f"  PASS same_block_and_nested_if (rc={rc}, no try/except)")


def test_cross_inner_loop():
    src = """
int fwd_cross_for(int n) {
    int s = 0;
    if (n > 0) {
        int i, j;
        for (i = 0; i < n; i++) {
            for (j = 0; j < n; j++) {
                s += 1;
                if (i == 2) { if (j == 1) goto out; }
            }
        }
        s += 100;
    out:
        s += 5;
    }
    return s;
}

int bwd_cross_while(int lim) {
    int outer = 0, total = 0;
    if (lim > 0) {
    restart:
        outer++;
        int k = 0;
        while (k < 4) {
            total++;
            k++;
            if (k == 2) { if (outer < lim) goto restart; }
        }
    }
    return total;
}

int bwd_inside_for_with_break_continue(int n) {
    int s = 0, i;
    for (i = 0; i < n; i++) {
        int tries = 0;
    retry:
        tries++;
        if (i == 1) continue;
        if (i == 4) break;
        s += i;
        if (tries < 2) goto retry;
    }
    return s;
}

int main(void) {
    int a = fwd_cross_for(4);                    /* 10 + 5 = 15 */
    int b = bwd_cross_while(3);                  /* 2 + 2 + 4 = 8 */
    int c = bwd_inside_for_with_break_continue(6); /* (0+0) + skip + (2+2) + (3+3) + break = 10 */
    return a + b + c;
}
"""
    rc, pycode = compile_and_run_all(src, "cross_inner_loop")
    assert "try:" in pycode and "except _G_out:" in pycode and "except _G_restart:" in pycode, (
        f"expected try/except for loop-crossing gotos:\n{pycode}"
    )
    print(f"  PASS cross_inner_loop (rc={rc}, try/except used for loop-crossing)")


def test_switch_style_dispatch():
    # In ASTIR, multi-branch dispatch is lowered as if/else-if chains; also verify
    # a real C switch inside a for loop with goto _default compiles cleanly.
    src = """
int dispatch_if_chain(int n) {
    int acc = 0, i;
    for (i = 0; i < n; i++) {
        int kind = i % 3;
        if (kind == 0) {
            acc += 1;
            if (i == 3) goto _default;
            continue;
        } else if (kind == 1) {
            acc += 2;
            goto _default;
        }
    _default:
        acc += 10;
    }
    return acc;
}
int main(void) { return dispatch_if_chain(6); }
"""
    rc, pycode = compile_and_run_all(src, "switch_style_dispatch")
    print(f"  PASS switch_style_dispatch (rc={rc})")

    # Also verify C switch inside for loop with goto _default (as in tccpp.c:preprocess_skip) compiles
    sw_src = """
int pp_like(int c, int flag) {
    int r = 0;
    for (;;) {
        switch (c) {
        case 1:
            if (flag) goto _default;
            r = 1;
            break;
        case 2:
            if (flag) goto _default;
            r = 2;
            break;
        default:
        _default:
            r += 10;
            return r;
        }
        return r;
    }
}
int main(void) { return pp_like(1, 1); }
"""
    with tempfile.TemporaryDirectory() as d:
        cpath = os.path.join(d, "pp_like.c")
        out = os.path.join(d, "pp_like.o")
        with open(cpath, "w") as f:
            f.write(sw_src)
        r = subprocess.run([ASTIR_TCC, "-c", cpath, "-o", out], capture_output=True, text=True)
        assert r.returncode == 0, f"pp_like switch-in-for failed to compile:\n{r.stderr}"
    print("  PASS switch_in_for_compiles (preprocess_skip pattern)")


def test_over_64_labels():
    lines = ["int many_labels(int x) {", "    int s = 0;"]
    for i in range(80):
        lines.append(f"    if (x == {i}) {{ int k = 0; L{i}: s += {i + 1}; if (++k < 2) goto L{i}; }}")
    lines.append("    return s;")
    lines.append("}")
    lines.append("int main(void) { return (many_labels(0) + many_labels(65) + many_labels(79)) & 255; }")
    src = "\n".join(lines) + "\n"
    rc, pycode = compile_and_run_all(src, "over_64_labels")
    assert "try:" not in pycode, "unexpected try: in over_64_labels"
    print(f"  PASS over_64_labels (80 labels, rc={rc}, no try/except)")

    # Label #70 (> 64) with a real jump-into-block must STILL be rejected!
    bad_lines = ["int bad_70(int x) {", "    int s = 0;"]
    for i in range(72):
        if i == 70:
            bad_lines.append("    if (x == 70) { L70: s += 70; }")
        else:
            bad_lines.append(f"    L{i}: s += 1;")
    bad_lines.append("    if (x > 0) goto L70;")
    bad_lines.append("    return s;")
    bad_lines.append("}")
    bad_lines.append("int main(void) { return bad_70(1); }")
    expect_astir_error("\n".join(bad_lines) + "\n", "bad_over_64_jump_into", "jump into block")
    print("  PASS over_64_labels_rejects_jump_into_L70")


def test_real_jump_into_block_errors():
    cases = [
        ("into_if_then", """
int f(int x) {
    if (x) goto bad;
    if (x == 0) {
    bad:
        return 1;
    }
    return 0;
}
int main(void) { return f(1); }
"""),
        ("then_to_else", """
int f(int x) {
    if (x) {
        goto in_else;
    } else {
    in_else:
        return 2;
    }
    return 0;
}
int main(void) { return f(1); }
"""),
        ("else_to_then", """
int f(int x) {
    if (x) {
    in_then:
        return 2;
    } else {
        goto in_then;
    }
    return 0;
}
int main(void) { return f(0); }
"""),
        ("into_while", """
int f(int x) {
    goto in_w;
    while (x > 0) {
    in_w:
        x--;
    }
    return x;
}
int main(void) { return f(3); }
"""),
        ("into_for", """
int f(int x) {
    int i;
    goto in_f;
    for (i = 0; i < x; i++) {
    in_f:
        x--;
    }
    return x;
}
int main(void) { return f(3); }
"""),
        ("into_do_while", """
int f(int x) {
    goto in_d;
    do {
    in_d:
        x--;
    } while (x > 0);
    return x;
}
int main(void) { return f(3); }
"""),
    ]
    for name, src in cases:
        expect_astir_error(src, name, "jump into block")
    print(f"  PASS real_jump_into_block_errors ({len(cases)}/{len(cases)} rejected)")


if __name__ == "__main__":
    print("Running test_astir_nested_goto...")
    test_minimal_bugreport()
    test_same_block_and_nested_if()
    test_cross_inner_loop()
    test_switch_style_dispatch()
    test_over_64_labels()
    test_real_jump_into_block_errors()
    print("ALL test_astir_nested_goto PASSED")
