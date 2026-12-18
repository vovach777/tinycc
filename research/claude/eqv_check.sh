#!/bin/bash
# Equivalence check: original tcc vs rewritten tcc must produce byte-identical
# outputs (-E and -c) on a corpus: upstream tests2, tests/*.c, and the original
# tinycc sources themselves.  Usage: eqv_check.sh <orig_tcc> <new_tcc_dir> <orig_src_dir>
O=$1; N=$2/tcc; S=$3; W=/tmp/abi/eqv; rm -rf $W/*; mkdir -p $W/o $W/n
inc="-I$S -I$S/include -B$S"
files=$(ls $S/tests/tests2/*.c $S/tests/*.c $S/tccpp.c $S/tccgen.c $S/tccelf.c $S/libtcc.c $S/tccasm.c $S/i386-asm.c $S/x86_64-gen.c $S/tcc.c $S/tccrun.c $S/tccdbg.c 2>/dev/null)
n=0; diffE=0; diffC=0; errsame=0
for f in $files; do
  b=$(basename $f .c)_$n; n=$((n+1))
  ( cd $(dirname $f); $O $inc -E $f -o $W/o/$b.i >/dev/null 2>&1; echo $? > $W/o/$b.Erc
    $N $inc -E $f -o $W/n/$b.i >/dev/null 2>&1; echo $? > $W/n/$b.Erc
    $O $inc -c $f -o $W/o/$b.o >$W/o/$b.log 2>&1; echo $? > $W/o/$b.rc
    $N $inc -c $f -o $W/n/$b.o >$W/n/$b.log 2>&1; echo $? > $W/n/$b.rc )
  cmp -s $W/o/$b.i $W/n/$b.i && cmp -s $W/o/$b.Erc $W/n/$b.Erc || { diffE=$((diffE+1)); echo "E-DIFF $f"; }
  cmp -s $W/o/$b.rc $W/n/$b.rc && cmp -s $W/o/$b.log $W/n/$b.log && { [ ! -f $W/o/$b.o ] || cmp -s $W/o/$b.o $W/n/$b.o; } || { diffC=$((diffC+1)); echo "C-DIFF $f"; }
done
echo "files=$n  preprocess-diffs=$diffE  compile-diffs=$diffC"
