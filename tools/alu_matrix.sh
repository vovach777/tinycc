#!/bin/sh
# usage: alu_matrix.sh <tinycc dir>   (LIBPY_ROOT must be set)
# ALU-матрица: gcc -fwrapv (эталон) против PCCIR и ASTIR, расхождения по операциям.
set -e
PY="${PYTHON:-python3}"
T=$(cd "$1" && pwd); D=$(mktemp -d); H=$(cd "$(dirname "$0")" && pwd)
LIBPY_ROOT="${LIBPY_ROOT:-$T/../libpy_repo}"
export PYTHONPATH="$LIBPY_ROOT:$T/tools"
trap 'rm -rf "$D"' EXIT
"$PY" "$H/gen_alu.py" "$D/alu.c"
"$PY" - "$D/alu.c" <<'PY'
import re,sys
p=sys.argv[1]; src=open(p).read()
src=src.replace('static void mix(unsigned long long x){ H = (H ^ x) * 1099511628211ULL; }',
 'static void mixl(int L,const char*e,int i,int j,unsigned long long x){ printf("%d %s i=%d j=%d %llx\\n",L,e,i,j,x); }')
out=[]
for ln,line in enumerate(src.split('\n'),1):
    out.append(re.sub(r'mix\(\(unsigned long long\)(.*?)\);', lambda m:'mixl(%d,"%s",i,j,(unsigned long long)%s);'%(ln,m.group(1).replace('"',''),m.group(1)), line))
open(p,'w').write('\n'.join(out))
PY
cd "$D"
gcc -w -O0 -fwrapv alu.c -o g && ./g > gcc.txt
"$T/pccir-tcc" -c alu.c -o alu.o && "$PY" -c "import pccir_to_py;open('p.py','w').write(pccir_to_py.materialize_file('alu.o'))" && "$PY" p.py > pccir.txt
"$T/astir-tcc" -B"$T" alu.c -o a.elf && "$PY" "$T/tools/elf_run.py" a.elf > astir.txt
"$PY" - <<'PY'
import collections, sys
fail = 0
g=open('gcc.txt').read().split('\n')
for nm in ['pccir','astir']:
    p=open(nm+'.txt').read().split('\n'); c=collections.Counter(); ex={}
    for a,b in zip(g,p):
        if a!=b: k=a.split(' i=')[0]; c[k]+=1; ex.setdefault(k,(a,b.split()[-1] if b else '?'))
    print(f"{nm}: {sum(c.values())} mismatch of {len(g)-1}")
    for k,v in c.most_common(40): print(f"  {v:5d}  line {ex[k][0]}  | got {ex[k][1]}")
    if sum(c.values()) > 0 or len(p) != len(g): fail = 1
sys.exit(fail)
PY
