#!/usr/bin/env node
// A small JavaScript host for wasm modules materialized by wasmmat.py.
//
// The program wasm module contains its own C library (memory, strings, malloc,
// printf, stdio).  Only OS-level calls cross this boundary: file descriptors
// (open/read/write/close/lseek/...), the process (exit, pid, environment) and
// time.  The same list, with arguments, is in docs/WASMGEN.md.
//
// Usage: node tools/wasmhost.js program.wasm [program arguments...]

'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const util = require('util');

class ExitError extends Error {
  constructor(code) { super('exit ' + code); this.code = code & 0xff; }
}

function readMeta(data) {
  let pos = 8;
  const uleb = () => {
    let n = 0, shift = 0;
    for (;;) {
      const b = data[pos++];
      n |= (b & 0x7f) << shift;
      if (!(b & 0x80)) return n;
      shift += 7;
    }
  };
  while (pos < data.length) {
    const sid = data[pos++];
    const size = uleb();
    const end = pos + size;
    if (sid === 0) {
      const nlen = uleb();
      const name = data.subarray(pos, pos + nlen).toString('utf8');
      if (name === 'wasmgen') {
        return JSON.parse(data.subarray(pos + nlen, end).toString('utf8'));
      }
    }
    pos = end;
  }
  throw new Error('no wasmgen metadata section in the wasm module');
}

function main() {
  if (process.argv.length < 3) {
    console.error('usage: node wasmhost.js program.wasm [args...]');
    process.exit(2);
  }
  const wasmPath = process.argv[2];
  const progArgs = process.argv.slice(3);
  const bytes = fs.readFileSync(wasmPath);
  const meta = readMeta(bytes);

  let memory = null;   // the module's own linear memory, once instantiated

  // scratch arena above the module's initial memory (its stack is below that)
  let scratchBase = meta.memory_pages * 65536;
  let scratchOff = 0;
  function alloc(n) {
    n = (n + 7) & ~7;
    if (scratchBase + scratchOff + n > memory.buffer.byteLength) {
      const have = memory.buffer.byteLength - scratchBase;
      const need = Math.ceil((scratchOff + n - have) / 65536);
      memory.grow(need);
    }
    const a = scratchBase + scratchOff;
    scratchOff += n;
    return a;
  }
  function putBytes(buf) {
    const a = alloc(buf.length);
    new Uint8Array(memory.buffer).set(buf, a);
    return a;
  }
  function putCStr(s) {
    return putBytes(Buffer.from(s + '\0', 'utf8'));
  }
  function readBytes(addr, n) {
    return Buffer.from(new Uint8Array(memory.buffer, Number(addr), Number(n)));
  }
  function writeBytes(addr, buf) {
    new Uint8Array(memory.buffer).set(buf, Number(addr));
  }
  function readCStr(addr) {
    const a = Number(addr);
    const u8 = new Uint8Array(memory.buffer);
    let e = a;
    while (e < u8.length && u8[e] !== 0) e++;
    return Buffer.from(u8.subarray(a, e)).toString('utf8');
  }
  function readCStrBuf(addr) {
    const a = Number(addr);
    const u8 = new Uint8Array(memory.buffer);
    let e = a;
    while (e < u8.length && u8[e] !== 0) e++;
    return Buffer.from(u8.subarray(a, e));
  }
  function writeI32(addr, v) {
    new DataView(memory.buffer).setInt32(Number(addr), v, true);
  }
  function writeI64(addr, v) {
    new DataView(memory.buffer).setBigInt64(Number(addr), BigInt(v), true);
  }

  let errnoAddr = 0;
  function errnoOf(e) {
    if (e && e.code && os.constants.errno[e.code] !== undefined)
      return os.constants.errno[e.code];
    if (e && typeof e.errno === 'number') return Math.abs(e.errno) || 5;
    return 5;
  }
  function setErrno(eOrCode) {
    const code = typeof eOrCode === 'number' ? eOrCode : errnoOf(eOrCode);
    writeI32(errnoAddr, code);
    return -1;
  }

  const fds = new Map();   // fd -> { pos } for descriptors opened here

  function fdPosition(fd) {
    return fds.has(fd) ? fds.get(fd).pos : null;
  }

  function jsOpen(p, flags, mode) {
    try {
      const fd = fs.openSync(p, flags, mode || 0o666);
      // seekable descriptors keep their position here, so lseek() works
      fds.set(fd, { pos: 0 });
      return fd;
    } catch (e) { return setErrno(e); }
  }
  function jsRead(fd, buf, off, len) {
    const pos = fdPosition(fd);
    try {
      if (pos === null) return fs.readSync(fd, buf, off, len, null);
      const n = fs.readSync(fd, buf, off, len, pos);
      if (n > 0) fds.get(fd).pos = pos + n;
      return n;
    } catch (e) { return setErrno(e); }
  }
  function jsWrite(fd, buf, off, len) {
    const pos = fdPosition(fd);
    try {
      if (pos === null) return fs.writeSync(fd, buf, off, len, null);
      const n = fs.writeSync(fd, buf, off, len, pos);
      if (n > 0) fds.get(fd).pos = pos + n;
      return n;
    } catch (e) { return setErrno(e); }
  }

  function putStat(addr, st) {
    const b = Buffer.alloc(96);
    const at = Math.floor((st.atimeMs || 0) / 1000);
    const mt = Math.floor((st.mtimeMs || 0) / 1000);
    const ct = Math.floor((st.ctimeMs || 0) / 1000);
    b.writeBigUInt64LE(BigInt(st.dev || 0), 0);
    b.writeBigUInt64LE(BigInt(st.ino || 0), 8);
    b.writeUInt32LE(st.mode >>> 0, 16);
    b.writeBigUInt64LE(BigInt(st.nlink || 0), 24);
    b.writeUInt32LE(st.uid >>> 0, 32);
    b.writeUInt32LE(st.gid >>> 0, 36);
    b.writeBigUInt64LE(BigInt(st.rdev || 0), 40);
    b.writeBigInt64LE(BigInt(Math.trunc(st.size || 0)), 48);
    b.writeBigInt64LE(BigInt(st.blksize || 4096), 56);
    b.writeBigInt64LE(BigInt(st.blocks || 0), 64);
    b.writeBigInt64LE(BigInt(at), 72);
    b.writeBigInt64LE(BigInt(mt), 80);
    b.writeBigInt64LE(BigInt(ct), 88);
    writeBytes(addr, b);
  }

  function jsStat(kind, p) {
    try {
      const st = kind === 'lstat' ? fs.lstatSync(p) : fs.statSync(p);
      return st;
    } catch (e) { setErrno(e); return null; }
  }

  function statAt(kind, p, buf) {
    const st = jsStat(kind, p);
    if (!st) return -1;
    putStat(buf, st);
    return 0;
  }

  function cEnvPointer(name) {
    const v = process.env[name];
    return v === undefined ? 0n : BigInt(putCStr(v));
  }

  let exp = null;
  const sjLive = new Set();
  let sjLast = 0;
  const atexitFns = [];
  const strerrorCache = new Map();
  function cStrerror(code) {
    if (!strerrorCache.has(code)) {
      let msg;
      try {
        msg = util.getSystemErrorMessage(code);
        if (msg && msg.startsWith('Unknown system error'))
          msg = util.getSystemErrorName(code);
      } catch (e) { msg = 'Unknown error ' + code; }
      strerrorCache.set(code, putCStr(msg || 'Unknown error'));
    }
    return BigInt(strerrorCache.get(code));
  }

  function readCStrIfAny(s) { return s; }

  function realpathCopy(pathPtr, resolvedPtr) {
    const p = readCStrBuf(pathPtr);
    try {
      const r = fs.realpathSync(p);
      if (!resolvedPtr) return BigInt(putCStr(r));
      const b = Buffer.from(r + '\0', 'utf8');
      writeBytes(resolvedPtr, b);
      return BigInt(resolvedPtr);
    } catch (e) { setErrno(e); return 0n; }
  }

  const math1 = {
    sin: Math.sin, cos: Math.cos, tan: Math.tan, asin: Math.asin, acos: Math.acos,
    atan: Math.atan, sinh: Math.sinh, cosh: Math.cosh, tanh: Math.tanh,
    exp: Math.exp, exp2: (x) => Math.pow(2, x), expm1: Math.expm1,
    log: Math.log, log2: Math.log2, log10: Math.log10, log1p: Math.log1p,
    sqrt: Math.sqrt, cbrt: Math.cbrt, fabs: Math.abs, ceil: Math.ceil,
    floor: Math.floor, trunc: Math.trunc, round: Math.round, nearbyint: Math.round,
    rint: Math.round, sign: Math.sign
  };
  const math2 = {
    pow: Math.pow, atan2: Math.atan2, fmod: (x, y) => x % y,
    hypot: (x, y) => Math.hypot(x, y), copysign: (x, y) => Math.sign(y) * Math.abs(x),
    fmax: Math.max, fmin: Math.min
  };
  for (const k of Object.keys(math1)) math1[k + 'f'] = math1[k];
  for (const k of Object.keys(math2)) math2[k + 'f'] = math2[k];

  function atomicAccess(p, size, op) {
    const dv = new DataView(memory.buffer);
    const a = Number(p);
    const big = size === 8;
    const get = () => big ? dv.getBigUint64(a, true)
      : size === 4 ? dv.getUint32(a, true) : size === 2 ? dv.getUint16(a, true) : dv.getUint8(a);
    const set = (v) => {
      if (big) dv.setBigUint64(a, BigInt.asUintN(64, BigInt(v)), true);
      else if (size === 4) dv.setUint32(a, Number(v) >>> 0, true);
      else if (size === 2) dv.setUint16(a, Number(v) & 0xffff, true);
      else dv.setUint8(a, Number(v) & 0xff);
    };
    return { get, set, big };
  }
  function atomicOp(c, size, p, v, newVal) {
    const m = atomicAccess(p, size);
    const old = m.get();
    let x, y;
    if (m.big) { x = old; y = BigInt.asUintN(64, BigInt(v)); }
    else { x = old; y = Number(v) >>> 0; }
    let r;
    if (c.includes('nand')) r = ~(x & y);
    else if (c.includes('add')) r = x + y;
    else if (c.includes('sub')) r = x - y;
    else if (c.includes('or')) r = x | y;
    else if (c.includes('xor')) r = x ^ y;
    else if (c.includes('and')) r = x & y;
    else r = y;                       // exchange
    m.set(r);
    return newVal ? m.get() : old;
  }
  function atomicCall(c) {
    let m = /^__atomic_(load|store|compare_exchange|exchange|fetch_add|fetch_sub|fetch_or|fetch_xor|fetch_and|fetch_nand|add_fetch|sub_fetch|or_fetch|xor_fetch|and_fetch|nand_fetch)_([1248])$/.exec(c);
    if (!m) return null;
    const op = m[1], size = Number(m[2]);
    if (op === 'load') return (p) => atomicAccess(p, size).get();
    if (op === 'store') return (p, v) => { atomicAccess(p, size).set(v); return 0; };
    if (op === 'compare_exchange') return (p, expected, v) => {
      const cur = atomicAccess(p, size).get();
      const exp = atomicAccess(expected, size).get();
      const eq = size === 8 ? BigInt(cur) === BigInt(exp) : cur === exp;
      if (eq) { atomicAccess(p, size).set(v); return 1; }
      atomicAccess(expected, size).set(cur);
      return 0;
    };
    const newVal = op.endsWith('_fetch');
    return (p, v) => atomicOp(c, size, p, v, newVal);
  }

  function callbacks(imp) {
    const c = imp.cfunc || imp.name;
    const afn = atomicCall(c);
    if (afn) return afn;
    if (math1[c]) return (x) => (c.endsWith('f') && c !== 'f' ? Math.fround(math1[c](Number(x)))
      : math1[c](Number(x)));
    if (math2[c]) return (x, y) => (c.endsWith('f') ? Math.fround(math2[c](Number(x), Number(y)))
      : math2[c](Number(x), Number(y)));
    switch (c) {
      case 'open': return (p, flags, mode) => jsOpen(readCStrBuf(p), Number(flags), Number(mode));
      case 'close': return (fd) => {
        try { fs.closeSync(Number(fd)); fds.delete(Number(fd)); return 0; }
        catch (e) { return setErrno(e); }
      };
      case 'read': return (fd, buf, n) => {
        const len = Number(n);
        if (!len) return 0n;
        const b = Buffer.alloc(len);
        const r = jsRead(Number(fd), b, 0, len);
        if (r < 0) return -1n;
        if (r > 0) writeBytes(buf, b.subarray(0, r));
        return BigInt(r);
      };
      case 'write': return (fd, buf, n) => {
        const len = Number(n);
        if (!len) return 0n;
        const b = Buffer.from(new Uint8Array(memory.buffer, Number(buf), len));
        const r = jsWrite(Number(fd), b, 0, len);
        return BigInt(r);
      };
      case 'lseek': return (fd, off, whence) => {
        const f = Number(fd);
        let info = fds.get(f);
        try {
          if (!info) {
            let st;
            try { st = fs.fstatSync(f); } catch (e) {}
            if (st) { info = { pos: 0 }; fds.set(f, info); } else return -1n;
          }
          let base;
          if (Number(whence) === 0) base = 0;
          else if (Number(whence) === 1) base = info.pos;
          else base = fs.fstatSync(f).size;
          const np = base + Number(off);
          if (np < 0) { setErrno(22); return -1n; }
          info.pos = np;
          return BigInt(np);
        } catch (e) { setErrno(e); return -1n; }
      };
      case 'pread': return (fd, buf, n, off) => {
        const len = Number(n);
        const b = Buffer.alloc(len);
        try {
          const r = fs.readSync(Number(fd), b, 0, len, Number(off));
          if (r > 0) writeBytes(buf, b.subarray(0, r));
          return BigInt(r);
        } catch (e) { setErrno(e); return -1n; }
      };
      case 'pwrite': return (fd, buf, n, off) => {
        const len = Number(n);
        const b = Buffer.from(new Uint8Array(memory.buffer, Number(buf), len));
        try { return BigInt(fs.writeSync(Number(fd), b, 0, len, Number(off))); }
        catch (e) { setErrno(e); return -1n; }
      };
      case 'fstat': return (fd, buf) => {
        try { putStat(buf, fs.fstatSync(Number(fd))); return 0; }
        catch (e) { return setErrno(e); }
      };
      case 'stat': return (p, buf) => statAt('stat', readCStrBuf(p), buf);
      case 'lstat': return (p, buf) => statAt('lstat', readCStrBuf(p), buf);
      case 'access': return (p, mode) => {
        try { fs.accessSync(readCStrBuf(p), Number(mode)); return 0; }
        catch (e) { return setErrno(e); }
      };
      case 'unlink': return (p) => {
        try { fs.unlinkSync(readCStrBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'remove': return (p) => {
        try { fs.unlinkSync(readCStrBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'rename': return (a, b) => {
        try { fs.renameSync(readCStrBuf(a), readCStrBuf(b)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'mkdir': return (p, mode) => {
        try { fs.mkdirSync(readCStrBuf(p), { mode: Number(mode) || 0o777 }); return 0; } catch (e) { return setErrno(e); }
      };
      case 'rmdir': return (p) => {
        try { fs.rmdirSync(readCStrBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'chmod': return (p, mode) => {
        try { fs.chmodSync(readCStrBuf(p), Number(mode)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'fsync': return (fd) => {
        try { fs.fsyncSync(Number(fd)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'getcwd': return (buf, size) => {
        try {
          const b = Buffer.from(process.cwd() + '\0', 'utf8');
          if (Number(size) && b.length > Number(size)) { setErrno(34); return 0n; }
          if (buf) { writeBytes(buf, b); return BigInt(buf); }
          return BigInt(putBytes(b));
        } catch (e) { setErrno(e); return 0n; }
      };
      case 'chdir': return (p) => {
        try { process.chdir(readCStrBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'getenv': return (p) => cEnvPointer(readCStr(p));
      case 'getpid': return () => process.pid;
      case 'getppid': return () => process.ppid;
      case 'getuid': return () => (typeof process.getuid === 'function' ? process.getuid() : 1000);
      case 'geteuid': return () => (typeof process.geteuid === 'function' ? process.geteuid() : 1000);
      case 'getgid': return () => (typeof process.getgid === 'function' ? process.getgid() : 1000);
      case 'getpwuid': return (uid) => {
        // a minimal struct passwd in the scratch arena: pw_name, pw_uid, pw_gid
        const name = process.env.USER || process.env.LOGNAME || os.userInfo().username || 'user';
        const p = alloc(64);
        const nb = putCStr(name);
        const d = new DataView(memory.buffer);
        d.setBigUint64(p + 0, BigInt(nb), true);       // pw_name
        d.setUint32(p + 8, Number(uid) >>> 0, true);    // pw_uid
        d.setUint32(p + 12, Number(uid) >>> 0, true);   // pw_gid
        d.setBigUint64(p + 16, BigInt(nb), true);       // pw_dir (not exact, only name is used)
        return BigInt(p);
      };
      case 'localtime': case 'gmtime': return (tp) => {
        const d = new Date(Number(tp) * 1000);
        const p = alloc(64);
        const dv = new DataView(memory.buffer);
        const local = c === 'localtime';
        dv.setInt32(p + 0, local ? d.getSeconds() : d.getUTCSeconds(), true);
        dv.setInt32(p + 4, local ? d.getMinutes() : d.getUTCMinutes(), true);
        dv.setInt32(p + 8, local ? d.getHours() : d.getUTCHours(), true);
        dv.setInt32(p + 12, local ? d.getDate() : d.getUTCDate(), true);
        dv.setInt32(p + 16, local ? d.getMonth() : d.getUTCMonth(), true);
        dv.setInt32(p + 20, (local ? d.getFullYear() : d.getUTCFullYear()) - 1900, true);
        dv.setInt32(p + 24, local ? d.getDay() : d.getUTCDay(), true);
        const y0 = new Date(Date.UTC(d.getUTCFullYear(), 0, 1));
        dv.setInt32(p + 28, Math.floor((d - y0) / 86400000), true);
        dv.setInt32(p + 32, local ? -d.getTimezoneOffset() * 60 : 0, true);
        dv.setBigInt64(p + 40, BigInt(local ? -d.getTimezoneOffset() * 60 : 0), true);
        dv.setBigUint64(p + 48, 0n, true);
        return BigInt(p);
      };
      case 'ldexpl': case 'ldexp': return (x, e) => Number(x) * Math.pow(2, Number(e));
      case 'ldexpf': return (x, e) => Math.fround(Number(x) * Math.pow(2, Number(e)));
      case 'time': return (tp) => {
        const t = Math.floor(Date.now() / 1000);
        if (Number(tp)) writeI64(tp, t);
        return BigInt(t);
      };
      case 'gettimeofday': return (tv) => {
        const ms = Date.now();
        const sec = Math.floor(ms / 1000);
        const usec = (ms - sec * 1000) * 1000;
        if (Number(tv)) {
          writeI64(tv, sec);
          writeI64(Number(tv) + 8, usec);
        }
        return 0;
      };
      case 'clock_gettime': return (clk, tp) => {
        let ns;
        if (Number(clk) === 0) ns = Date.now() * 1000000;
        else ns = Math.floor(Number(process.hrtime.bigint()));
        writeI64(tp, Math.floor(ns / 1e9));
        writeI64(Number(tp) + 8, ns % 1e9);
        return 0;
      };
      case 'nanosleep': return () => 0;
      case 'sleep': return () => 0;
      case 'usleep': return () => 0;
      case 'sched_yield': return () => 0;
      case 'exit': return (code) => { throw new ExitError(Number(code)); };
      case '_exit': return (code) => { throw new ExitError(Number(code)); };
      case 'abort': return () => { throw new ExitError(134); };
      case 'atexit': return (fn) => { atexitFns.push(fn); return 0; };
      case 'atomic_signal_fence': case 'atomic_thread_fence': return () => 0;
      case 'atomic_flag_test_and_set': case 'atomic_flag_test_and_set_explicit':
        return (p) => { const m = atomicAccess(p, 1); const old = m.get(); m.set(1); return old; };
      case 'atomic_flag_clear': case 'atomic_flag_clear_explicit':
        return (p) => { atomicAccess(p, 1).set(0); return 0; };
      case '__atomic_is_lock_free': return (size) => [1, 2, 4, 8].includes(Number(size)) ? 1 : 0;
      case 'setvbuf': return () => 0;
      case 'setbuf': return () => 0;
      case 'setlinebuf': return () => 0;
      case 'signal': return () => 0n;
      case 'sigaction': return () => 0;
      case 'sigemptyset': return () => 0;
      case 'sigfillset': return () => 0;
      case 'sigaddset': return () => 0;
      case 'sigdelset': return () => 0;
      case 'sigismember': return () => 0;
      case 'sigprocmask': return () => 0;
      case 'kill': return () => 0;
      case 'isatty': return (fd) => {
        const f = Number(fd);
        return ((f === 1 && process.stdout.isTTY) || (f === 2 && process.stderr.isTTY) || (f === 0 && process.stdin.isTTY)) ? 1 : 0;
      };
      case '__errno_location': return () => BigInt(errnoAddr);
      case '__libpy_assert_fail': return (file, line, expr) => {
        const msg = `${readCStr(file)}:${Number(line)}: assertion '${readCStr(expr)}' failed\n`;
        process.stderr.write(msg);
        throw new ExitError(134);
      };
      case '__wasmgen_die': return (kind, x, y, wid) => {
        const wh = meta.where || [];
        const where = wh[Number(wid)] ?? '?';
        const k = Number(kind);
        let msg;
        if (k === 1)
          msg = `pygen: variable length array of ${x} elements at ${where} (UB, C11 6.7.6.2p5)`;
        else if (k === 2)
          msg = `pygen: variable length array of ${x} * ${y} bytes at ${where}: the size does not fit`;
        else if (k === 3)
          msg = `pygen: out of memory: a variable length array of ${x} bytes at ${where}`;
        else if (k === 4)
          msg = 'pygen: longjmp to a setjmp in the scope of a variable length array that has been left (UB, ISO C 7.13.2.1p2)';
        else if (k === 5)
          msg = `pygen: out of memory: ${x} bytes on the stack at ${where}`;
        else if (k === 6)
          msg = `pygen: stack overflow: no memory for a frame of ${x} bytes (${where})`;
        else
          msg = `pygen: runtime diagnostic ${k} at ${where}`;
        process.stderr.write(msg + '\n');
        throw new ExitError(1);
      };
      case '__fidx_unknown': return (addr) => {
        const name = (meta.cabi || {})[hex(addr)] || ('0x' + BigInt.asUintN(64, addr).toString(16));
        if (['setjmp', '_setjmp', 'sigsetjmp', '__sigsetjmp'].includes(name)) {
          process.stderr.write("pygen: setjmp called through a pointer (UB, ISO C 7.13.1.1: setjmp is a macro)\n");
          throw new ExitError(134);
        }
        const msg = readCStrIfAny(name);
        console.error(`pygen: call to ${name} through a pointer is not supported in wasm`);
        throw new Error(`pygen: call to ${name} through a pointer is not supported in wasm`);
      };
      case '__sj_enter': case 'sj_enter': return () => {
        sjLast += 1;
        sjLive.add(sjLast);
        return BigInt(sjLast);
      };
      case '__sj_leave': case 'sj_leave': return (a) => {
        sjLive.delete(Number(a));
        return undefined;
      };
      case 'setjmp': return () => {
        process.stderr.write("pygen: setjmp called through a pointer (UB, ISO C 7.13.1.1: setjmp is a macro)\n");
        throw new ExitError(134);
      };
      case 'longjmp': case '_longjmp': case 'siglongjmp': return (env, val) => {
        const a = Number(new DataView(memory.buffer).getBigInt64(Number(env), true));
        if (!a) {
          process.stderr.write("pygen: longjmp with a jmp_buf no setjmp filled (UB, ISO C 7.13.2.1)\n");
          throw new ExitError(134);
        }
        if (!sjLive.has(a)) {
          process.stderr.write("pygen: longjmp to a setjmp whose function has returned, or to a jmp_buf no setjmp filled (UB, ISO C 7.13.2.1)\n");
          throw new ExitError(134);
        }
        let v = Number(val);
        if (v === 0) v = 1;
        exp.__lj_env.value = BigInt(env);
        exp.__lj_val.value = BigInt(v);
        return undefined;
      };
      case 'strerror': return (code) => cStrerror(Number(code));
      case 'strtod': case 'strtold': case 'strtof': return (s, endp) => {
        const str = readCStr(s);
        const m = /^[\t\n\v\f\r ]*([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan))/i.exec(str);
        if (!m) {
          if (Number(endp)) writeI64(endp, BigInt(s));
          return 0;
        }
        if (Number(endp)) writeI64(endp, BigInt(Number(s) + m[0].length));
        const v = parseFloat(m[1]);
        return Number.isNaN(v) ? NaN : v;
      };
      case 'atof': return (s) => parseFloat(readCStr(s));
      case 'realpath': return (p, resolved) => realpathCopy(p, resolved);
      case 'readlink': return (p, buf, size) => {
        try {
          const r = Buffer.from(fs.readlinkSync(readCStrBuf(p)), 'utf8');
          const n = Math.min(r.length, Number(size));
          writeBytes(buf, r.subarray(0, n));
          return BigInt(n);
        } catch (e) { setErrno(e); return -1n; }
      };
      case 'system': return (cmd) => {
        const c = readCStr(cmd);
        if (!c) return 1;
        const r = require('child_process').spawnSync(c, { shell: true, stdio: 'inherit' });
        return r.status === null ? 127 : r.status;
      };
      case 'sysconf': return (name) => {
        if (Number(name) === 8) return 4096n;   // _SC_PAGESIZE
        return -1n;
      };
      case 'getrusage': return (who, buf) => {
        try { writeBytes(buf, Buffer.alloc(144)); return 0; } catch (e) { return -1; }
      };
      default: return null;
    }
  }

  function hex(v) { return '0x' + BigInt.asUintN(64, BigInt(v)).toString(16); }

  const imports = { env: {} };
  for (const imp of meta.imports) {
    const fn = callbacks(imp);
    if (!fn) {
      imports.env[imp.name] = () => { throw new Error(`wasm host: import ${imp.cfunc} is not supported in node`); };
      continue;
    }
    const result = imp.result;
    imports.env[imp.name] = (...args) => {
      const r = fn(...args);
      if (result === 'void' || result === undefined || result === '') return undefined;
      if (result === 'f64' || result === 'f32' || result === 'double' || result === 'float')
        return Number(r);
      // integers cross as wasm i64 (wasmmat's calling convention for imports)
      return BigInt.asIntN(64, BigInt(r === undefined ? 0 : r));
    };
  }

  const inst = new WebAssembly.Instance(new WebAssembly.Module(bytes), imports);
  exp = inst.exports;
  memory = exp.memory;
  if (!memory) throw new Error('the wasm module does not export memory');
  errnoAddr = alloc(8);

  // argv layout: [argc, argv[0..argc-1], NULL]
  const entry = meta.entry;
  const einfo = (meta.functions || {})[entry];
  let args = [];
  if (einfo && einfo.params.length) {
    const argv0 = path.basename(progArgs.length ? wasmPath : wasmPath);
    const all = [argv0].concat(progArgs);
    const ptrs = all.map((s) => putBytes(Buffer.from(s + '\0', 'utf8')));
    ptrs.push(0);
    const vec = alloc(ptrs.length * 8);
    const dv = new DataView(memory.buffer);
    for (let i = 0; i < ptrs.length; i++) dv.setBigUint64(vec + i * 8, BigInt(ptrs[i]), true);
    args = [BigInt(all.length), BigInt(vec), 0n].slice(0, einfo.params.length);
  }

  let code = 0;
  try {
    if (!exp[entry]) throw new Error(`entry ${entry} is not exported`);
    const r = exp[entry](...args);
    if (meta.atexit && exp[meta.atexit]) exp[meta.atexit]();
    code = r === undefined ? 0 : Number(BigInt.asIntN(64, BigInt(r))) & 0xff;
  } catch (e) {
    if (e instanceof ExitError) {
      code = e.code;
    } else {
      process.stderr.write(String(e && e.stack || e) + '\n');
      code = 1;
    }
  }
  process.exitCode = code;
}

main();
