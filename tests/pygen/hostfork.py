"""A program that forks as a guest of another one in Python: its children end inside it."""
import sys, importlib.util
spec = importlib.util.spec_from_file_location("prog", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
print("status", m._c.start(m.main, 2, ["prog"]))
