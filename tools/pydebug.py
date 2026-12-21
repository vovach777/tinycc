"""pydebug: debug aids of the cross compiler (Vladimir's rule of 21.12: the compiler built
into Python goes without them, so it is not bloated).  pymat imports this module only when
a debug option asks for it; pyinsights uses pymat's analysis the same way.

-Walign: the point of infection — a cast whose accesses the compiler itself sent to a fork
or to the slow path (declared __unaligned / packed stays silent).
"""


def walign(g):
    """Warnings of -Walign for one translated function (pymat.FuncGen after gen())."""
    msgs = []
    how = {}
    for i, f in g.acc_fact.items():
        info = g.roots.get(f[0])
        if info is None or info["kind"] != "claim":
            continue
        d = g.acc_dec.get(i)
        if d == "slow" or (isinstance(d, tuple) and d[1] not in g.flag_of):
            how.setdefault(f[0], set()).add("slow path")
        elif isinstance(d, tuple):
            how.setdefault(f[0], set()).add("fork")
    for root, hs in sorted(how.items(), key=lambda kv: g.roots[kv[0]]["at"]):
        info = g.roots[root]
        msgs.append(("warning", f"{g.where(info['line'])}: alignment {info['n']} of "
                     f"the cast is not proven: {' and '.join(sorted(hs))} ({g.f.name})"))
    return msgs
