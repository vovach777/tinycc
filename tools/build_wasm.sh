#!/bin/sh
# Build wasm modules of the real programs from the same sources and recipes as
# vos/programs, without the network and without the Python materializer for the
# programs themselves (wasmmat.py only turns the ELF into wasm).
#
#   sh tools/build_wasm.sh OUT [busybox] [busybox-yield] [ffmpeg] [sqlite3] [tinycc]
#
# busybox-yield is busybox.wasm materialized with --copy-stack --yield-loops
# (100000 back edges by default, WASM_YIELD_LOOPS overrides it) so a pure
# wasm counting loop returns to the scheduler and to the host event loop.
#
# OUT receives busybox.wasm, ffmpeg.wasm, ... (and busybox.native for
# comparison).  Source tarballs are taken from build/src (override BUILD_SRC).
# Everything is compiled with this tree's py-tcc and wasm_libc.c; wasm_libc.o is
# linked before libpy.a so a program's own strong definitions win over the weak
# library ones.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/.." && pwd)
root=$(cd "$top/.." && pwd)
[ $# -gt 0 ] || { sed -n '2,14s/^# \{0,1\}//p' "$0"; exit 2; }
OUT=$1; shift
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
[ $# -gt 0 ] || set -- busybox ffmpeg

PY_TCC=$top
BUILD_SRC=${BUILD_SRC:-$root/build/src}
VOS_PROGRAMS=${VOS_PROGRAMS:-$root/vos/programs}
JOBS=${JOBS:-$(nproc 2>/dev/null || echo 2)}
PY=python3
export PY_TCC
PYCC=$VOS_PROGRAMS/pycc
OBJ=$OUT/.obj
mkdir -p "$OBJ"
LIBPY_A=$OBJ/libpy.a
WASM_LIBC_O=$OBJ/wasm_libc.o

say() { echo "== $*"; }
need() { [ -f "$1" ] || { echo "missing $1" >&2; exit 1; }; }

say "libpy.a and wasm_libc.o"
$PY "$top/tools/pycabi.py" -o "$LIBPY_A"
"$top/py-tcc" -c -w "$top/lib/wasm/wasm_libc.c" -o "$WASM_LIBC_O"

materialize() {
    # $1 = ELF with pygen IR, $2 = output wasm
    PYTHONHASHSEED=0 $PY "$top/tools/wasmmat.py" "$1" -o "$2"
}

build_busybox() {
    say "busybox"
    need "$BUILD_SRC/busybox-1.36.1.tar.bz2"
    need "$BUILD_SRC/musl-1.2.6.tar.gz"
    B=$OUT/busybox-build
    S=$B/busybox-1.36.1
    M=$B/musl-1.2.6
    O=$B/obj
    cfg_sig=$(cat "$VOS_PROGRAMS/busybox/config" "$VOS_PROGRAMS/busybox/busybox.diff" "$VOS_PROGRAMS/busybox/musl.diff" | cksum)
    old_sig=$(cat "$B/config.sig" 2>/dev/null || true)
    if [ ! -d "$S" ] || [ ! -d "$M" ] || [ ! -f "$B/files.txt" ] || [ "$cfg_sig" != "$old_sig" ]; then
        rm -rf "$B"; mkdir -p "$B" "$O"
        tar --no-same-owner -xf "$BUILD_SRC/busybox-1.36.1.tar.bz2" -C "$B"
        tar --no-same-owner -xf "$BUILD_SRC/musl-1.2.6.tar.gz" -C "$B"
        patch -s -p1 -d "$S" < "$VOS_PROGRAMS/busybox/busybox.diff"
        patch -s -p1 -d "$M" < "$VOS_PROGRAMS/busybox/musl.diff"
        cp "$VOS_PROGRAMS/busybox/config" "$S/.config"
        (cd "$S" && yes '' | make oldconfig > "$B/make.log" 2>&1; make -j"$JOBS" SKIP_STRIP=y busybox_unstripped >> "$B/make.log" 2>&1) \
            || { tail -n 20 "$B/make.log"; exit 1; }
        printf '%s\n' "$cfg_sig" > "$B/config.sig"
    fi
    mkdir -p "$O"
    if [ -f "$S/busybox" ]; then cp "$S/busybox" "$OUT/busybox.native"
    elif [ -f "$S/busybox_unstripped" ]; then cp "$S/busybox_unstripped" "$OUT/busybox.native"; fi
    bb_here=$VOS_PROGRAMS/busybox
    cc_bb() { "$PYCC" -std=c11 -U__STDC_NO_ATOMICS__ -U__STDC_NO_THREADS__ -I"$bb_here/shim" \
        -include "$bb_here/shim/pre.h" -D_GNU_SOURCE "$@"; }
    src_bb() {
        f=$1; o=$2; n=$(basename "$f" .c); shift 2
        (cd "$S" && cc_bb "$@" -Iinclude -Ilibbb -include include/autoconf.h -DNDEBUG -D_LARGEFILE_SOURCE \
            -D_LARGEFILE64_SOURCE -D_FILE_OFFSET_BITS=64 '-DBB_VER="1.36.1"' "-DKBUILD_BASENAME=\"$n\"" \
            "-DKBUILD_MODNAME=\"$n\"" -c "$f" -o "$O/$o")
    }
    (cd "$S" && find . -name '*.o' ! -name built-in.o ! -path './scripts/*' | sed 's/\.o$/.c/' | sort) > "$B/files.txt"
    while read -r f; do
        case $f in
            ./libbb/appletlib.c) continue;;
            ./libbb/herror_msg.c|./libbb/inet_common.c|./libbb/xconnect.c|./libbb/login.c)
                continue;;
        esac
        [ ! -f "$S/$f" ] || src_bb "$f" "$(echo "$f" | sed 's,^\./,,; s,/,_,g; s,\.c$,.o,')"
    done < "$B/files.txt"
    src_bb ./libbb/appletlib.c appletlib.o -Dmain=bb_main
    for f in "$bb_here"/port/*.c "$M"/src/regex/reg*.c "$M"/src/regex/tre-mem.c "$M"/src/regex/glob.c; do
        [ -f "$f" ] || continue
        cc_bb -Dhidden= -I"$M/src/regex" -c "$f" -o "$O/port_$(basename "$f" .c).o"
    done
    "$top/py-tcc" -ar rcs "$B/all.a" "$O"/*.o
    "$top/py-tcc" -w -nostdlib "$O/appletlib.o" "$O/port_port.o" "$B/all.a" "$WASM_LIBC_O" "$LIBPY_A" -o "$B/busybox.elf"
    # busybox's shell forks/execs/waits, which needs the copyable stack
    PYTHONHASHSEED=0 $PY "$top/tools/wasmmat.py" "$B/busybox.elf" -o "$OUT/busybox.wasm" --copy-stack
}

build_busybox_yield() {
    say "busybox-yield"
    [ -f "$OUT/busybox-build/busybox.elf" ] || build_busybox
    PYTHONHASHSEED=0 $PY "$top/tools/wasmmat.py" "$OUT/busybox-build/busybox.elf" \
        -o "$OUT/busybox_yield.wasm" --copy-stack --yield-loops "${WASM_YIELD_LOOPS:-100000}"
}

build_ffmpeg() {
    say "ffmpeg"
    need "$BUILD_SRC/ffmpeg-4.4.5.tar.xz"
    B=$OUT/ffmpeg-build
    if [ ! -d "$B/build/config.h" ] && [ ! -f "$B/build/config.h" ]; then
        rm -rf "$B"; mkdir -p "$B/build"
        tar --no-same-owner -xf "$BUILD_SRC/ffmpeg-4.4.5.tar.xz" -C "$B"
        "$PYCC" -c "$VOS_PROGRAMS/ffmpeg/dead_x86.c" -o "$B/dead_x86.o"
        sed 's|a+=("$LIBPY_A")|a+=("$WASM_LIBC_O" "$LIBPY_A")|' "$VOS_PROGRAMS/ffmpeg/cc" > "$B/ffcc"
        cp "$VOS_PROGRAMS/ffmpeg/ar" "$B/ffar"
        chmod +x "$B/ffcc" "$B/ffar"
        (cd "$B/build" && WASM_LIBC_O=$WASM_LIBC_O LIBPY_A=$LIBPY_A PYCC=$PYCC \
            ../ffmpeg-4.4.5/configure --cc="$B/ffcc" --ld="$B/ffcc" --ar="$B/ffar" --nm=nm --ranlib=true \
            --enable-cross-compile --target-os=none --arch=generic --disable-asm --disable-inline-asm --disable-x86asm \
            --disable-pthreads --disable-w32threads --disable-os2threads --disable-network --disable-autodetect --disable-doc \
            --disable-debug --disable-stripping --disable-runtime-cpudetect --disable-ffplay --disable-ffprobe --disable-iconv \
            --disable-everything --disable-avdevice --disable-postproc --disable-swscale-alpha --enable-protocol=file,pipe \
            --enable-demuxer=matroska,mp3,h264,mjpeg,image2,rawvideo --enable-muxer=matroska,mp3,h264,mjpeg,image2,rawvideo \
            --enable-decoder=mp3,h264,mjpeg,bmp,ppm,rawvideo --enable-encoder=mjpeg,bmp,ppm,rawvideo \
            --enable-parser=h264,mpegaudio,mjpeg,bmp --enable-bsf=h264_mp4toannexb,extract_extradata \
            --enable-filter=scale,crop,format --extra-libs="$B/dead_x86.o" > configure.log 2>&1) \
            || { tail -n 5 "$B/build/configure.log"; exit 1; }
    fi
    rm -f "$B/build/ffmpeg" "$B/build/ffmpeg_g"
    (cd "$B/build" && WASM_LIBC_O=$WASM_LIBC_O LIBPY_A=$LIBPY_A PYCC=$PYCC \
        make -j"$JOBS" ffmpeg > make.log 2>&1) \
        || { tail -n 15 "$B/build/make.log"; exit 1; }
    materialize "$B/build/ffmpeg" "$OUT/ffmpeg.wasm"
}

build_sqlite3() {
    say "sqlite3"
    need "$BUILD_SRC/sqlite-amalgamation-3520000.zip"
    B=$OUT/sqlite3-build
    S=$B/sqlite-amalgamation-3520000
    if [ ! -d "$S" ]; then
        rm -rf "$B"; mkdir -p "$B"
        unzip -q "$BUILD_SRC/sqlite-amalgamation-3520000.zip" -d "$B"
    fi
    for n in sqlite3 shell; do
        "$PYCC" -I"$S" -DSQLITE_THREADSAFE=0 -DSQLITE_OMIT_LOAD_EXTENSION -c "$S/$n.c" -o "$B/$n.o"
    done
    "$top/py-tcc" -w -nostdlib "$B/shell.o" "$B/sqlite3.o" "$WASM_LIBC_O" "$LIBPY_A" -o "$B/sqlite3.elf"
    materialize "$B/sqlite3.elf" "$OUT/sqlite3.wasm"
}

build_tinycc() {
    say "tinycc"
    B=$OUT/tinycc-build
    mkdir -p "$B"
    "$PYCC" -I"$top" -DTCC_TARGET_PY '-DCONFIG_TCCDIR="/usr/lib/tcc"' -DCONFIG_TCC_STATIC -DCONFIG_TCC_SEMLOCK=0 \
        -DCONFIG_TCC_BACKTRACE=0 "$top/tcc.c" "$WASM_LIBC_O" "$LIBPY_A" -o "$B/tcc.elf"
    materialize "$B/tcc.elf" "$OUT/tcc.wasm"
}

for p in "$@"; do
    "build_$(echo "$p" | tr '-' '_')"
done
