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
const { Scheduler, Process, Pipe, ExitError, TerminateError } = require(path.join(__dirname, 'wasmproc.js'));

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

// A forked child starts from a freshly instantiated module: its static data
// already equals the parent's initial image.  Copy only the 64 KiB pages the
// parent changed since then; untouched (mostly zero) pages stay lazy, which
// keeps a fork's memory proportional to what the parent actually uses.
function copyChangedPages(srcMem, dstMem, nbytes) {
  const src = Buffer.from(srcMem.buffer, 0, nbytes);
  const dst = Buffer.from(dstMem.buffer, 0, nbytes);
  const PAGE = 65536;
  for (let off = 0; off < nbytes; off += PAGE) {
    const end = Math.min(off + PAGE, nbytes);
    const a = src.subarray(off, end);
    const b = dst.subarray(off, end);
    if (!a.equals(b)) a.copy(b);
  }
}

function main() {
  if (process.argv.length < 3) {
    console.error('usage: node wasmhost.js program.wasm [args...]');
    process.exit(2);
  }
  const wasmPath = process.argv[2];
  const progArgs = process.argv.slice(3);
  const rootBytes = fs.readFileSync(wasmPath);
  const rootMeta = readMeta(rootBytes);
  const rootModule = { bytes: rootBytes, meta: rootMeta, module: new WebAssembly.Module(rootBytes), name: wasmPath };

  let meta = rootMeta;
  let memory = null;   // the module's own linear memory, once instantiated
  let sched = null;
  let currentProc = null;
  let interactiveMode = false;
  let hostSigintPending = false;
  let idleWake = null;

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
  function readPtrArray(addr) {
    const arr = [];
    if (!Number(addr)) return arr;
    const dv = new DataView(memory.buffer);
    const u8 = new Uint8Array(memory.buffer);
    for (let p = Number(addr); p + 8 <= u8.length; p += 8) {
      const v = dv.getBigUint64(p, true);
      if (v === 0n) break;
      arr.push(readCStr(v));
    }
    return arr;
  }
  function writeI32(addr, v) {
    new DataView(memory.buffer).setInt32(Number(addr), v, true);
  }
  function writeI64(addr, v) {
    new DataView(memory.buffer).setBigInt64(Number(addr), BigInt(v), true);
  }

  let errnoAddr = 0;
  let lastErrno = 0;
  let ctimePtr = 0;
  let fdFlags = new Map();
  let mmapMaps = new Map();
  let dirState = new Map();
  let cwd = '/';
  let env = new Map();
  function errnoOf(e) {
    if (e && e.code && os.constants.errno[e.code] !== undefined)
      return os.constants.errno[e.code];
    if (e && typeof e.errno === 'number') return Math.abs(e.errno) || 5;
    return 5;
  }
  function setErrno(eOrCode) {
    const code = typeof eOrCode === 'number' ? eOrCode : errnoOf(eOrCode);
    lastErrno = code;
    writeI32(errnoAddr, code);
    return -1;
  }

  let fdTable = new Map();   // logical fd -> shared { kind, nodeFd|pipe, pos, flags, refs }

  function resolvePath(p) {
    // callers pass either a JS string or a Buffer (readCStrBuf)
    if (Buffer.isBuffer(p)) p = p.toString('utf8');
    return path.resolve(cwd || '/', p);
  }
  function resolvePathBuf(p) {
    // may be a Buffer, a JS string, or a raw wasm pointer (BigInt)
    if (typeof p === 'bigint' || typeof p === 'number') return resolvePath(readCStr(p));
    if (Buffer.isBuffer(p)) return resolvePath(p.toString('utf8'));
    return resolvePath(String(p));
  }

  function allocFd() {
    let n = 0;
    while (fdTable.has(n)) n++;
    return n;
  }

  function installFdObj(fd, obj) {
    obj.refs++;
    fdTable.set(fd, obj);
    return fd;
  }

  function dropFdRef(obj) {
    if (!obj) return;
    obj.refs--;
    if (obj.refs > 0) return;
    if (obj.kind === 'pipe') {
      if (obj.readable) obj.pipe.removeReader();
      if (obj.writable) obj.pipe.removeWriter();
    } else if (obj.kind === 'file' && obj.nodeFd > 2) {
      try { fs.closeSync(obj.nodeFd); } catch (e) {}
    }
  }

  function fileFd(fd) {
    const obj = fdTable.get(fd);
    return obj && obj.kind === 'file' ? obj : null;
  }
  function pipeFd(fd) {
    const obj = fdTable.get(fd);
    return obj && obj.kind === 'pipe' ? obj : null;
  }
  function resolveFd(fd) {
    const o = fileFd(fd);
    return o ? o.nodeFd : fd;
  }

  function withZeroUmask(fn) {
    let old = 0, changed = false;
    try { old = process.umask(0); changed = true; } catch (e) {}
    try { return fn(); } finally {
      if (changed) { try { process.umask(old); } catch (e) {} }
    }
  }
  function pollFd(proc, f, ms) {
    const obj = f < 0 ? null : fdTable.get(f);
    if (!obj) { setErrno(9); return -1; }
    const isReady = (o) => {
      if (o.kind !== 'pipe') return true;
      const pipe = o.pipe;
      return o.readable ? (pipe.len > 0 || pipe.writers <= 0)
                         : (pipe.readers <= 0 || pipe.len < pipe.capacity);
    };
    const prev = proc.pending && proc.pending.kind === 'poll' ? proc.pending : null;
    if (prev) proc.pending = null;
    if (isReady(obj)) return 1;
    if (ms === 0) return 0;
    let deadline = prev ? prev.deadline : null;
    if (deadline === null) deadline = ms > 0 ? sched.clockMs + ms : undefined;
    if (deadline !== undefined && sched.clockMs >= deadline) return 0;
    proc.pending = {
      kind: 'poll',
      canRun: () => isReady(obj) ||
        (deadline !== undefined && sched.clockMs >= deadline),
      wakeAt: deadline,
      deadline
    };
    proc.suspend('blocked');
    return 0;
  }
  function jsOpen(p, flags, mode) {
    try {
      const pstr = typeof p === 'string' ? p : (Buffer.isBuffer(p) ? p.toString('utf8') : readCStr(p));
      const dfd = devFdNumber(pstr);
      if (dfd !== null) {
        const obj = fdTable.get(dfd);
        if (!obj) { setErrno(2); return -1; }
        const fd = installFdObj(allocFd(), obj);
        if (Number(flags) & 0o2000000) fdFlags.set(fd, 1);  // O_CLOEXEC
        return fd;
      }
      const m = (Number(mode) || 0o666) & ~procUmask;
      const nf = withZeroUmask(() => fs.openSync(resolvePath(pstr), flags, m));
      const obj = { kind: 'file', nodeFd: nf, pos: 0, flags: Number(flags) || 0, refs: 0 };
      const fd = installFdObj(allocFd(), obj);
      if (Number(flags) & 0o2000000) fdFlags.set(fd, 1);  // O_CLOEXEC
      return fd;
    } catch (e) { return setErrno(e); }
  }
  function jsRead(fd, buf, off, len) {
    const st = fileFd(fd);
    if (!st) { setErrno(9); return -1; }
    const pos = st.pos;
    try {
      if (pos === null) return fs.readSync(st.nodeFd, buf, off, len, null);
      const n = fs.readSync(st.nodeFd, buf, off, len, pos);
      if (n > 0) st.pos = pos + n;
      return n;
    } catch (e) { return setErrno(e); }
  }
  function jsWrite(fd, buf, off, len) {
    const st = fileFd(fd);
    if (!st) { setErrno(9); return -1; }
    const pos = st.pos;
    try {
      if (pos === null) return fs.writeSync(st.nodeFd, buf, off, len, null);
      const n = fs.writeSync(st.nodeFd, buf, off, len, pos);
      if (n > 0) st.pos = pos + n;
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

  function devFdNumber(p) {
    const m = /^\/dev\/fd\/(\d+)$/.exec(String(p));
    return m ? Number(m[1]) : null;
  }
  function pipeStat(len) {
    return {
      dev: 0, ino: 0, mode: 0o010600, nlink: 1, uid: 1000, gid: 1000,
      rdev: 0, size: len || 0, blksize: 4096, blocks: 0,
      atimeMs: Date.now(), mtimeMs: Date.now(), ctimeMs: Date.now()
    };
  }
  function statOfFd(fd) {
    const obj = fdTable.get(fd);
    if (!obj) return null;
    if (obj.kind === 'pipe') return pipeStat(obj.pipe.len);
    try { return fs.fstatSync(obj.nodeFd); } catch (e) { return null; }
  }
  function jsStat(kind, p) {
    try {
      if (devFdNumber(p) !== null) {
        const st = statOfFd(devFdNumber(p));
        if (!st) { setErrno(2); return null; }
        return st;
      }
      const rp = resolvePath(p);
      const st = kind === 'lstat' ? fs.lstatSync(rp) : fs.statSync(rp);
      return st;
    } catch (e) { setErrno(e); return null; }
  }

  function statAt(kind, p, buf) {
    const st = jsStat(kind, p);
    if (!st) return -1;
    putStat(buf, st);
    return 0;
  }

  // A string the program owns (getcwd(NULL), realpath(NULL), getenv, strerror)
  // must live in the program's own heap: the program may free() it.  putBytes
  // writes into the host scratch arena, which only ever grows and is not
  // malloc's memory (ash does free(getpwd()), and free() then corrupted it).
  function heapBytes(b) {
    try {
      if (exp && typeof exp.malloc === 'function') {
        const p = exp.malloc(BigInt(b.length));
        if (p) {
          writeBytes(Number(p), b);
          return Number(p);
        }
      }
    } catch (e) {}
    return putBytes(b);
  }
  function cEnvPointer(name) {
    if (envPtrs.has(name)) return envPtrs.get(name);
    const v = env.get(name);
    const ptr = v === undefined ? 0n : BigInt(heapBytes(Buffer.from(v + '\0', 'utf8')));
    envPtrs.set(name, ptr);
    return ptr;
  }

  function realpathCopy(p, resolved) {
    try {
      const rp = fs.realpathSync(resolvePathBuf(p));
      const b = Buffer.from(rp + '\0', 'utf8');
      const dst = Number(resolved) ? Number(resolved) : heapBytes(b);
      writeBytes(dst, b);
      return BigInt(dst);
    } catch (e) { setErrno(e); return 0n; }
  }

  let exp = null;
  let sjLive = new Set();
  let sjLast = 0;
  let atexitFns = [];
  let strerrorCache = new Map();
  let envPtrs = new Map();
  let procUmask = 0o022;
  function cStrerror(code) {
    if (!strerrorCache.has(code)) {
      let msg;
      try {
        msg = util.getSystemErrorMessage(-Math.abs(code));
        if (msg) msg = msg.charAt(0).toUpperCase() + msg.slice(1);
      } catch (e) { msg = null; }
      if (!msg) msg = 'Unknown error ' + code;
      strerrorCache.set(code, heapBytes(Buffer.from(msg + '\0', 'utf8')));
    }
    return BigInt(strerrorCache.get(code));
  }

  function readCStrIfAny(s) { return s; }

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

  // ---- popen/pclose: synthetic descriptors handled entirely in this process
  let popenFds = new Map();
  let nextPopenFd = 1000;
  function waitStatus(r) {
    if (r.status !== null && r.status !== undefined) return (r.status & 0xff) << 8;
    if (r.signal) return (os.constants.signals[r.signal] || 1) & 0x7f;
    return 127 << 8;
  }
  function shQuote(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'"; }

  // ---- signals: dispositions, masks, pending set, synchronous delivery
  const SA_RESTART = 0x10000000, SA_NODEFER = 0x40000000, SA_RESETHAND = 0x80000000;
  let sigActions = new Map();          // sig -> {handler: BigInt, mask: BigInt, flags: number}
  let nodeSigHandlers = new Map();       // sig -> listener, while the OS needs one
  let sigMask = 0n;
  let sigPending = 0n;
  const sigNameByNum = new Map();
  for (const [nm, num] of Object.entries(os.constants.signals || {})) {
    if (!sigNameByNum.has(num)) sigNameByNum.set(num, nm);
  }
  const sigBit = (s) => 1n << BigInt(s - 1);
  const getSigAction = (s) => sigActions.get(s) || { handler: 0n, mask: 0n, flags: 0 };
  let addrToName = null;
  function handlerName(addr) {
    if (!addrToName) {
      addrToName = new Map();
      for (const [name, info] of Object.entries(meta.functions || {})) {
        if (!addrToName.has(info.addr)) addrToName.set(info.addr, name);
      }
    }
    return addrToName.get(Number(addr)) || null;
  }
  function syncNodeSignal(s) {
    // SIGINT (2) is handled by the host's own listener so that Ctrl-C can
    // interrupt the foreground wasm process, not just the node process.
    if (s === 2) return;
    // OS signal listeners belong to the root process only; children are
    // delivered signals by the scheduler.
    if (sched && sched.root && currentProc && currentProc !== sched.root) return;
    const name = sigNameByNum.get(s);
    if (!name) return;
    const act = getSigAction(s);
    const want = act.handler === 1n || act.handler > 1n;
    if (want && !nodeSigHandlers.has(s)) {
      const h = () => {
        try {
          if (sigMask & sigBit(s)) sigPending |= sigBit(s);
          else deliverSignal(s);
        } catch (e) {
          if (e instanceof ExitError) process.exit(e.code);
          throw e;
        }
      };
      try { process.on(name, h); nodeSigHandlers.set(s, h); } catch (e) {}
    } else if (!want && nodeSigHandlers.has(s)) {
      try { process.removeListener(name, nodeSigHandlers.get(s)); } catch (e) {}
      nodeSigHandlers.delete(s);
    }
  }
  function defaultSignal(s) {
    if (sched && sched.root && currentProc && currentProc !== sched.root) {
      throw new TerminateError(s);
    }
    const name = sigNameByNum.get(s);
    if (name) {
      try {
        const h = () => {};
        process.on(name, h);
        process.removeListener(name, h);
      } catch (e) {}
      try { process.kill(process.pid, name); } catch (e) {}
    }
    // If the OS disposition could not be restored, leave with the conventional status.
    throw new ExitError(128 + s);
  }
  function deliverSignal(s) {
    const act = getSigAction(s);
    if (act.handler === 0n) { defaultSignal(s); return; }
    if (act.handler === 1n) return;
    const saved = sigMask;
    let next = saved | act.mask;
    if (!(act.flags & SA_NODEFER)) next |= sigBit(s);
    if (act.flags & SA_RESETHAND) {
      sigActions.set(s, { handler: 0n, mask: 0n, flags: 0 });
      syncNodeSignal(s);
    }
    sigMask = next;
    try {
      const name = handlerName(act.handler);
      if (!name || !exp || typeof exp[name] !== 'function')
        throw new Error('wasm host: no function for signal handler 0x' +
          BigInt.asUintN(64, act.handler).toString(16));
      exp[name](BigInt(s));
    } finally {
      sigMask = saved;
    }
    drainPending();
  }
  function drainPending() {
    for (;;) {
      let found = 0;
      for (let s = 1; s <= 64; s++) {
        const bit = sigBit(s);
        if ((sigPending & bit) && !(sigMask & bit)) { found = s; break; }
      }
      if (!found) return;
      sigPending &= ~sigBit(found);
      deliverSignal(found);
    }
  }
  function raiseSignal(s) {
    if (!(s > 0 && s < 65)) { setErrno(22); return -1; }
    const act = getSigAction(s);
    if (act.handler === 1n) return 0;
    if (sigMask & sigBit(s)) { sigPending |= sigBit(s); return 0; }
    deliverSignal(s);
    return 0;
  }
  function readSigset(p) { return new DataView(memory.buffer).getBigUint64(Number(p), true); }
  function writeSigset(p, v) {
    new DataView(memory.buffer).setBigUint64(Number(p), BigInt.asUintN(64, BigInt(v)), true);
  }
  function signalSystem(cmd) {
    const active = [...sigActions.values()].some((a) => a.handler !== 0n);
    if (!active) {
      const r = require('child_process').spawnSync(cmd, { shell: true, stdio: 'inherit' });
      return waitStatus(r);
    }
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'wasmsig-'));
    const logPath = path.join(dir, 'kills');
    fs.writeFileSync(logPath, '');
    const shim =
      "kill() { last=''; for a in \"$@\"; do last=\"$a\"; done; " +
      "if [ \"$last\" = \"$WASMGEN_PID\" ]; then printf '%s\\n' \"$*\" >> \"$WASMGEN_KILL_LOG\"; " +
      "else command kill \"$@\"; fi; }\n";
    const r = require('child_process').spawnSync(shim + cmd, {
      shell: true, stdio: 'inherit',
      env: { ...process.env, WASMGEN_PID: String(process.pid), WASMGEN_KILL_LOG: logPath }
    });
    let lines = [];
    try { lines = fs.readFileSync(logPath, 'utf8').split('\n').filter((x) => x.trim()); } catch (e) {}
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) {}
    for (const line of lines) {
      const parts = line.trim().split(/\s+/);
      const last = parts[parts.length - 1];
      if (Number(last) !== process.pid && Number(last) !== 0) continue;
      let tok = parts[0];
      if (tok.startsWith('-')) tok = tok.slice(1);
      let s = /^\d+$/.test(tok) ? Number(tok)
        : (os.constants.signals[tok.startsWith('SIG') ? tok : 'SIG' + tok] || 0);
      if (s > 0) {
        if (s === 0) continue;
        raiseSignal(s);
      }
    }
    return waitStatus(r);
  }

  function writeTm(p, d, local) {
    const dv = new DataView(memory.buffer);
    const y = local ? d.getFullYear() : d.getUTCFullYear();
    dv.setInt32(p + 0, local ? d.getSeconds() : d.getUTCSeconds(), true);
    dv.setInt32(p + 4, local ? d.getMinutes() : d.getUTCMinutes(), true);
    dv.setInt32(p + 8, local ? d.getHours() : d.getUTCHours(), true);
    dv.setInt32(p + 12, local ? d.getDate() : d.getUTCDate(), true);
    dv.setInt32(p + 16, local ? d.getMonth() : d.getUTCMonth(), true);
    dv.setInt32(p + 20, y - 1900, true);
    dv.setInt32(p + 24, local ? d.getDay() : d.getUTCDay(), true);
    const y0 = Date.UTC(y, 0, 1);
    const cur = local ? Date.UTC(y, d.getMonth(), d.getDate()) : Date.UTC(y, d.getUTCMonth(), d.getUTCDate());
    dv.setInt32(p + 28, Math.floor((cur - y0) / 86400000), true);
    dv.setInt32(p + 32, 0, true);
    dv.setBigInt64(p + 40, BigInt(local ? -d.getTimezoneOffset() * 60 : 0), true);
    dv.setBigUint64(p + 48, 0n, true);
    return p;
  }
  const DAY_S = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const DAY_L = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  const MON_S = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const MON_L = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
    'August', 'September', 'October', 'November', 'December'];
  function readTm(p) {
    const dv = new DataView(memory.buffer);
    return {
      sec: dv.getInt32(p + 0, true), min: dv.getInt32(p + 4, true), hour: dv.getInt32(p + 8, true),
      mday: dv.getInt32(p + 12, true), mon: dv.getInt32(p + 16, true), year: dv.getInt32(p + 20, true),
      wday: dv.getInt32(p + 24, true), yday: dv.getInt32(p + 28, true), isdst: dv.getInt32(p + 32, true),
      gmtoff: Number(dv.getBigInt64(p + 40, true))
    };
  }
  const pad = (v, n, ch) => String(Math.abs(v)).padStart(n, ch || '0');
  function formatTm(fmt, tm) {
    let out = '';
    for (let i = 0; i < fmt.length; i++) {
      if (fmt[i] !== '%') { out += fmt[i]; continue; }
      i++;
      if (i >= fmt.length) { out += '%'; break; }
      const c = fmt[i];
      switch (c) {
        case '%': out += '%'; break;
        case 'Y': out += pad(tm.year + 1900, 4); break;
        case 'y': out += pad((tm.year + 1900) % 100, 2); break;
        case 'm': out += pad(tm.mon + 1, 2); break;
        case 'd': out += pad(tm.mday, 2); break;
        case 'e': out += pad(tm.mday, 2, ' '); break;
        case 'H': out += pad(tm.hour, 2); break;
        case 'I': out += pad(((tm.hour % 12) || 12), 2); break;
        case 'M': out += pad(tm.min, 2); break;
        case 'S': out += pad(tm.sec, 2); break;
        case 'a': out += DAY_S[tm.wday] || '?'; break;
        case 'A': out += DAY_L[tm.wday] || '?'; break;
        case 'b': out += MON_S[tm.mon] || '?'; break;
        case 'B': out += MON_L[tm.mon] || '?'; break;
        case 'j': out += pad(tm.yday + 1, 3); break;
        case 'p': out += tm.hour < 12 ? 'AM' : 'PM'; break;
        case 'u': out += String(tm.wday === 0 ? 7 : tm.wday); break;
        case 'w': out += String(tm.wday); break;
        case 'C': out += pad(Math.floor((tm.year + 1900) / 100), 2); break;
        case 'F': out += pad(tm.year + 1900, 4) + '-' + pad(tm.mon + 1, 2) + '-' + pad(tm.mday, 2); break;
        case 'T':
        case 'X': out += pad(tm.hour, 2) + ':' + pad(tm.min, 2) + ':' + pad(tm.sec, 2); break;
        case 'R': out += pad(tm.hour, 2) + ':' + pad(tm.min, 2); break;
        case 'k': out += pad(tm.hour, 2, ' '); break;
        case 'l': out += pad(((tm.hour % 12) || 12), 2, ' '); break;
        case 'P': out += tm.hour < 12 ? 'am' : 'pm'; break;
        case 'z': {
          const off = tm.gmtoff || 0;
          const s = off < 0 ? '-' : '+';
          const a = Math.abs(off);
          out += s + pad(Math.floor(a / 3600), 2) + pad(Math.floor((a % 3600) / 60), 2);
          break;
        }
        case 'Z': out += (tm.gmtoff || 0) === 0 ? 'UTC' : 'GMT' + (tm.gmtoff < 0 ? '-' : '+') + pad(Math.floor(Math.abs(tm.gmtoff) / 3600), 2); break;
        case 's': out += String(Math.floor(Date.UTC(tm.year + 1900, tm.mon, tm.mday, tm.hour, tm.min, tm.sec) / 1000) - (tm.gmtoff || 0)); break;
        default: out += '%' + c; break;
      }
    }
    return out;
  }

  function callbacks(proc, imp) {
    const c = imp.cfunc || imp.name;
    const afn = atomicCall(c);
    if (afn) return afn;
    if (math1[c]) return (x) => (c.endsWith('f') && c !== 'f' ? Math.fround(math1[c](Number(x)))
      : math1[c](Number(x)));
    if (math2[c]) return (x, y) => (c.endsWith('f') ? Math.fround(math2[c](Number(x), Number(y)))
      : math2[c](Number(x), Number(y)));
    switch (c) {
      case 'open': return (p, flags, mode) => jsOpen(p, Number(flags), Number(mode));
      case 'close': return (fd) => {
        const f = Number(fd);
        if (popenFds.has(f)) { popenFds.delete(f); return 0; }
        const obj = fdTable.get(f);
        if (!obj) { setErrno(9); return -1; }
        fdTable.delete(f);
        fdFlags.delete(f);
        dropFdRef(obj);
        return 0;
      };
      case 'read': return (fd, buf, n) => {
        const len = Number(n);
        if (!len) return 0n;
        const f = Number(fd);
        if (proc.pending && proc.pending.kind === 'read') proc.pending = null;
        const rec = popenFds.get(f);
        if (rec) {
          const avail = rec.buf ? rec.buf.length - rec.pos : 0;
          if (avail <= 0) return 0n;
          const take = Math.min(len, avail);
          writeBytes(buf, rec.buf.subarray(rec.pos, rec.pos + take));
          rec.pos += take;
          return BigInt(take);
        }
        const obj = fdTable.get(f);
        if (!obj) { setErrno(9); return -1n; }
        if (obj.kind === 'pipe') {
          if (obj.pipe.len === 0 && obj.pipe.writers > 0) {
            proc.pending = {
              kind: 'read',
              canRun: () => obj.pipe.len > 0 || obj.pipe.writers <= 0
            };
            proc.suspend('blocked');
            return 0n;
          }
          const data = obj.pipe.read(len);
          if (!data || data.length === 0) return 0n;
          writeBytes(buf, data);
          return BigInt(data.length);
        }
        const b = Buffer.alloc(len);
        const r = jsRead(f, b, 0, len);
        if (r < 0) return -1n;
        if (r > 0) writeBytes(buf, b.subarray(0, r));
        return BigInt(r);
      };
      case 'write': return (fd, buf, n) => {
        const len = Number(n);
        if (!len) return 0n;
        const f = Number(fd);
        if (proc.pending && proc.pending.kind === 'write') proc.pending = null;
        const b = Buffer.from(new Uint8Array(memory.buffer, Number(buf), len));
        const rec = popenFds.get(f);
        if (rec) {
          if (rec.mode !== 'w') { setErrno(9); return -1n; }
          rec.chunks.push(b);
          return BigInt(len);
        }
        const obj = fdTable.get(f);
        if (!obj) { setErrno(9); return -1n; }
        if (obj.kind === 'pipe') {
          const res = obj.pipe.write(b);
          if (res.epipe) {
            setErrno(32);
            raiseSignal(13);
            return -1n;
          }
          if (res.n === 0 && res.block) {
            proc.pending = {
              kind: 'write',
              canRun: () => obj.pipe.readers <= 0 || obj.pipe.len < obj.pipe.capacity
            };
            proc.suspend('blocked');
            return 0n;
          }
          return BigInt(res.n);
        }
        const r = jsWrite(f, b, 0, len);
        if (r < 0 && lastErrno === 32) raiseSignal(13);
        return BigInt(r);
      };
      case 'lseek': return (fd, off, whence) => {
        const f = Number(fd);
        const obj = fdTable.get(f);
        if (!obj) { setErrno(9); return -1n; }
        if (obj.kind !== 'file') { setErrno(29); return -1n; }
        try {
          let base;
          if (Number(whence) === 0) base = 0;
          else if (Number(whence) === 1) base = obj.pos === null ? 0 : obj.pos;
          else base = fs.fstatSync(obj.nodeFd).size;
          const np = base + Number(off);
          if (np < 0) { setErrno(22); return -1n; }
          obj.pos = np;
          return BigInt(np);
        } catch (e) { return setErrno(e), -1n; }
      };
      case 'pread': return (fd, buf, n, off) => {
        const len = Number(n);
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1n; }
        const b = Buffer.alloc(len);
        try {
          const r = fs.readSync(obj.nodeFd, b, 0, len, Number(off));
          if (r > 0) writeBytes(buf, b.subarray(0, r));
          return BigInt(r);
        } catch (e) { setErrno(e); return -1n; }
      };
      case 'pwrite': return (fd, buf, n, off) => {
        const len = Number(n);
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1n; }
        const b = Buffer.from(new Uint8Array(memory.buffer, Number(buf), len));
        try { return BigInt(fs.writeSync(obj.nodeFd, b, 0, len, Number(off))); }
        catch (e) { setErrno(e); return -1n; }
      };
      case 'fstat': case 'fstat64': return (fd, buf) => {
        const st = statOfFd(Number(fd));
        if (!st) { setErrno(9); return -1; }
        putStat(buf, st);
        return 0;
      };
      case 'stat': return (p, buf) => statAt('stat', readCStrBuf(p), buf);
      case 'lstat': return (p, buf) => statAt('lstat', readCStrBuf(p), buf);
      case 'access': return (p, mode) => {
        try {
          const s = readCStr(p);
          if (devFdNumber(s) !== null) {
            if (!fdTable.has(devFdNumber(s))) { setErrno(2); return -1; }
            return 0;
          }
          fs.accessSync(resolvePath(s), Number(mode));
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'unlink': return (p) => {
        try { fs.unlinkSync(resolvePathBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'remove': return (p) => {
        try { fs.unlinkSync(resolvePathBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'rename': return (a, b) => {
        try { fs.renameSync(resolvePathBuf(a), resolvePathBuf(b)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'mkdir': return (p, mode) => {
        try {
          const m = (Number(mode) || 0o777) & ~procUmask;
          withZeroUmask(() => fs.mkdirSync(resolvePathBuf(p), { mode: m }));
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'rmdir': return (p) => {
        try { fs.rmdirSync(resolvePathBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'chmod': return (p, mode) => {
        try { fs.chmodSync(resolvePathBuf(p), Number(mode)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'fsync': return (fd) => {
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1; }
        try { fs.fsyncSync(obj.nodeFd); return 0; } catch (e) { return setErrno(e); }
      };
      case 'getcwd': return (buf, size) => {
        try {
          const b = Buffer.from((cwd || '/') + '\0', 'utf8');
          if (Number(size) && b.length > Number(size)) { setErrno(34); return 0n; }
          if (buf) { writeBytes(buf, b); return BigInt(buf); }
          return BigInt(heapBytes(b));
        } catch (e) { setErrno(e); return 0n; }
      };
      case 'chdir': return (p) => {
        try {
          const rp = resolvePath(readCStr(p));
          const st = fs.statSync(rp);
          if (!st.isDirectory()) { setErrno(20); return -1; }
          cwd = rp;
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'getenv': return (p) => cEnvPointer(readCStr(p));
      case 'getpid': return () => BigInt(proc.pid);
      case 'getppid': return () => BigInt(proc.ppid);
      case 'getuid': return () => (typeof process.getuid === 'function' ? process.getuid() : 1000);
      case 'geteuid': return () => (typeof process.geteuid === 'function' ? process.geteuid() : 1000);
      case 'getgid': return () => (typeof process.getgid === 'function' ? process.getgid() : 1000);
      case 'getpwuid': return (uid) => {
        let u;
        try { u = os.userInfo(); } catch (e) { u = { username: 'user', uid: 1000, gid: 1000, homedir: '/', shell: '/bin/sh' }; }
        if (Number(uid) !== (typeof process.getuid === 'function' ? process.getuid() : u.uid)) return 0n;
        const p = heapBytes(Buffer.alloc(48));
        const ptrs = [
          putCStr(u.username || 'user'), putCStr('x'), putCStr(''),
          putCStr(u.homedir || '/'), putCStr(u.shell || '/bin/sh')
        ];
        const d = new DataView(memory.buffer);
        d.setBigUint64(p + 0, BigInt(ptrs[0]), true);     // pw_name
        d.setBigUint64(p + 8, BigInt(ptrs[1]), true);     // pw_passwd
        d.setUint32(p + 16, (u.uid >>> 0), true);         // pw_uid
        d.setUint32(p + 20, (u.gid >>> 0), true);         // pw_gid
        d.setBigUint64(p + 24, BigInt(ptrs[2]), true);    // pw_gecos
        d.setBigUint64(p + 32, BigInt(ptrs[3]), true);    // pw_dir
        d.setBigUint64(p + 40, BigInt(ptrs[4]), true);    // pw_shell
        return BigInt(p);
      };
      case 'localtime': case 'gmtime': return (tp) => {
        const sec = Number(new DataView(memory.buffer).getBigInt64(Number(tp), true));
        const d = new Date(sec * 1000);
        const p = heapBytes(Buffer.alloc(64));
        writeTm(p, d, c === 'localtime');
        return BigInt(p);
      };
      case 'gmtime_r': case 'localtime_r': return (tp, res) => {
        if (!Number(res)) return 0n;
        const sec = Number(new DataView(memory.buffer).getBigInt64(Number(tp), true));
        const d = new Date(sec * 1000);
        writeTm(Number(res), d, c === 'localtime_r');
        return BigInt(res);
      };
      case 'asctime': return (tp) => {
        const tm = readTm(Number(tp));
        const s = `${DAY_S[tm.wday] || '?'} ${MON_S[tm.mon] || '?'} ${pad(tm.mday, 2, ' ')} ` +
          `${pad(tm.hour, 2)}:${pad(tm.min, 2)}:${pad(tm.sec, 2)} ${pad(tm.year + 1900, 4)}\n`;
        return BigInt(heapBytes(Buffer.from(s + '\0', 'utf8')));
      };
      case 'ctime': return (tp) => {
        const sec = Number(new DataView(memory.buffer).getBigInt64(Number(tp), true));
        const d = new Date(sec * 1000);
        const s = `${DAY_S[d.getDay()]} ${MON_S[d.getMonth()]} ${pad(d.getDate(), 2, ' ')} ` +
          `${pad(d.getHours(), 2)}:${pad(d.getMinutes(), 2)}:${pad(d.getSeconds(), 2)} ${pad(d.getFullYear(), 4)}\n`;
        if (!ctimePtr) ctimePtr = heapBytes(Buffer.alloc(Buffer.byteLength(s) + 1));
        writeBytes(ctimePtr, Buffer.from(s + '\0', 'utf8'));
        return BigInt(ctimePtr);
      };
      case 'dup': return (fd) => {
        const o = Number(fd);
        const obj = fdTable.get(o);
        if (!obj) { setErrno(9); return -1; }
        const n = allocFd();
        obj.refs++;
        fdTable.set(n, obj);
        fdFlags.delete(n);
        return n;
      };
      case 'dup2': return (oldfd, newfd) => {
        const o = Number(oldfd), n = Number(newfd);
        if (o < 0 || n < 0) { setErrno(9); return -1; }
        if (o === n) {
          if (!fdTable.has(o)) { setErrno(9); return -1; }
          fdFlags.delete(n);
          return n;
        }
        const obj = fdTable.get(o);
        if (!obj) { setErrno(9); return -1; }
        const old = fdTable.get(n);
        if (old) { fdTable.delete(n); fdFlags.delete(n); dropFdRef(old); }
        obj.refs++;
        fdTable.set(n, obj);
        fdFlags.delete(n);
        return n;
      };
      case 'pipe': return (fdsPtr) => {
        const pipe = new Pipe();
        const rd = { kind: 'pipe', pipe, readable: true, writable: false, refs: 0 };
        const wr = { kind: 'pipe', pipe, readable: false, writable: true, refs: 0 };
        pipe.addReader();
        pipe.addWriter();
        const r = installFdObj(allocFd(), rd);
        const w = installFdObj(allocFd(), wr);
        writeI32(Number(fdsPtr), r);
        writeI32(Number(fdsPtr) + 4, w);
        return 0;
      };
      case 'fork': return () => {
        if (proc.pending && proc.pending.kind === 'fork') {
          const pend = proc.pending;
          proc.pending = null;
          return pend.role === 'parent' ? BigInt(pend.pid) : 0n;
        }
        if (!meta.copy_stack) { setErrno(38); return -1n; }
        proc.pending = { kind: 'fork' };
        proc.suspend('forking');
        return 0n;
      };
      case 'execve': return (pPath, argvPtr, envpPtr) => {
        const argv = readPtrArray(argvPtr);
        const envMap = Number(envpPtr)
          ? new Map(readPtrArray(envpPtr).map((s) => {
              const i = s.indexOf('=');
              return i < 0 ? [s, ''] : [s.slice(0, i), s.slice(i + 1)];
            }))
          : new Map(env);
        return startExec(proc, readCStr(pPath), argv, envMap);
      };
      case 'execv': return (pPath, argvPtr) => {
        return startExec(proc, readCStr(pPath), readPtrArray(argvPtr), new Map(env));
      };
      case 'execvp': return (pFile, argvPtr) => {
        const argv = readPtrArray(argvPtr);
        const resolved = searchPath(proc, readCStr(pFile), new Map(env));
        if (resolved.error) { setErrno(resolved.error); return -1; }
        return startExec(proc, resolved.path, argv, new Map(env));
      };
      case 'waitpid': return (pid, statusPtr, opts) => doWaitProc(proc, Number(pid), statusPtr, Number(opts));
      case 'wait': return (statusPtr) => doWaitProc(proc, -1, statusPtr, 0);
      case 'strftime': return (s, max, fmt, tp) => {
        const str = formatTm(readCStr(fmt), readTm(Number(tp)));
        const lim = Number(max);
        if (lim === 0 || str.length + 1 > lim) return 0n;
        writeBytes(s, Buffer.from(str + '\0', 'utf8'));
        return BigInt(str.length);
      };
      case 'difftime': return (a, b) => Number(a) - Number(b);
      case 'ldexpl': case 'ldexp': return (x, e) => Number(x) * Math.pow(2, Number(e));
      case 'ldexpf': return (x, e) => Math.fround(Number(x) * Math.pow(2, Number(e)));
      case 'frexpl': case 'frexp': return (x, ep) => {
        x = Number(x);
        let e = 0;
        if (x !== 0 && Number.isFinite(x)) {
          const b = new DataView(new ArrayBuffer(8));
          b.setFloat64(0, Math.abs(x), false);
          const bits = b.getBigUint64(0, false);
          const be = Number((bits >> 52n) & 0x7ffn);
          e = (be === 0 ? -1022 : be - 1022);
          const m = x / Math.pow(2, e);
          if (Math.abs(m) >= 1) { e += 1; }
        }
        writeI32(Number(ep), e);
        return x === 0 || !Number.isFinite(x) ? x : x / Math.pow(2, e);
      };
      case 'frexpf': return (x, ep) => Math.fround(callbacks(proc, { cfunc: 'frexp' })(Number(x), ep));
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
        const c = Number(clk);
        if (c < 0 || c > 7) { setErrno(22); return -1; }
        let ns;
        if (c === 0) ns = Date.now() * 1000000;
        else ns = Math.floor(Number(process.hrtime.bigint()));
        writeI64(tp, Math.floor(ns / 1e9));
        writeI64(Number(tp) + 8, ns % 1e9);
        return 0;
      };
      case 'nanosleep': return (req, rem) => {
        if (!Number(req)) { setErrno(14); return -1; }
        const dv = new DataView(memory.buffer);
        const sec = Number(dv.getBigInt64(Number(req), true));
        const nsec = Number(dv.getBigInt64(Number(req) + 8, true));
        if (sec < 0 || nsec < 0 || nsec >= 1000000000) { setErrno(22); return -1; }
        const ms = sec * 1000 + Math.floor(nsec / 1000000);
        if (meta.copy_stack) {
          if (proc.pending && proc.pending.kind === 'nanosleep') {
            proc.pending = null;
            if (Number(rem)) { writeI64(rem, 0); writeI64(Number(rem) + 8, 0); }
            return 0;
          }
          if (ms > 0) {
            proc.pending = {
              kind: 'nanosleep', wakeAt: sched.clockMs + ms,
              canRun: () => sched.clockMs >= proc.pending.wakeAt
            };
            proc.suspend('blocked');
            return -1;
          }
        } else if (ms > 0) {
          try {
            const sab = new SharedArrayBuffer(4);
            Atomics.wait(new Int32Array(sab), 0, 0, ms);
          } catch (e) {}
        }
        if (Number(rem)) { writeI64(rem, 0); writeI64(Number(rem) + 8, 0); }
        return 0;
      };
      case 'sleep': return (sec) => {
        const ms = Math.max(0, Number(sec) || 0) * 1000;
        if (meta.copy_stack) {
          if (proc.pending && proc.pending.kind === 'sleep') { proc.pending = null; return 0; }
          if (ms > 0) {
            proc.pending = {
              kind: 'sleep', wakeAt: sched.clockMs + ms,
              canRun: () => sched.clockMs >= proc.pending.wakeAt
            };
            proc.suspend('blocked');
            return -1;
          }
        }
        return 0;
      };
      case 'usleep': return (usec) => {
        const ms = Math.ceil((Number(usec) || 0) / 1000);
        if (meta.copy_stack) {
          if (proc.pending && proc.pending.kind === 'usleep') { proc.pending = null; return 0; }
          if (ms > 0) {
            proc.pending = {
              kind: 'usleep', wakeAt: sched.clockMs + ms,
              canRun: () => sched.clockMs >= proc.pending.wakeAt
            };
            proc.suspend('blocked');
            return -1;
          }
        }
        return 0;
      };
      case 'clock': return () => BigInt(Number(process.hrtime.bigint() / 1000n));
      case 'mktime': return (tp) => {
        try {
          const tm = readTm(Number(tp));
          const d = new Date(tm.year + 1900, tm.mon, tm.mday, tm.hour, tm.min, tm.sec, 0);
          const t = Math.floor(d.getTime() / 1000);
          if (!Number.isFinite(t)) return -1n;
          writeTm(Number(tp), d, true);
          return BigInt(t);
        } catch (e) { return -1n; }
      };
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
      case 'signal': return (sig, handler) => {
        const s = Number(sig);
        if (s <= 0 || s >= 65 || s === 9 || s === 19) { setErrno(22); return -1n; }
        const old = getSigAction(s);
        sigActions.set(s, { handler: BigInt(handler), mask: 0n, flags: SA_RESTART });
        syncNodeSignal(s);
        return old.handler;
      };
      case 'sigaction': return (sig, act, old) => {
        const s = Number(sig);
        const was = getSigAction(s);
        if (Number(act)) {
          const dv = new DataView(memory.buffer);
          const handler = dv.getBigUint64(Number(act), true);
          const mask = dv.getBigUint64(Number(act) + 8, true);
          const flags = dv.getUint32(Number(act) + 16, true);
          if ((flags & ~(SA_RESTART | SA_NODEFER | SA_RESETHAND)) ||
              (handler > 1n && !(flags & SA_RESTART)) || s === 9 || s === 19) {
            setErrno(22); return -1;
          }
          sigActions.set(s, { handler, mask, flags });
          syncNodeSignal(s);
        } else if (!(s > 0 && s < 65)) {
          setErrno(22); return -1;
        }
        if (Number(old)) {
          writeI64(old, was.handler);
          writeI64(Number(old) + 8, was.mask);
          writeI32(Number(old) + 16, was.flags | 0);
          writeI32(Number(old) + 20, 0);
        }
        return 0;
      };
      case 'sigemptyset': return (s) => { writeBytes(s, Buffer.alloc(8)); return 0; };
      case 'sigfillset': return (s) => { writeBytes(s, Buffer.alloc(8, 0xff)); return 0; };
      case 'sigaddset': case 'sigdelset': case 'sigismember': return (s, sig) => {
        const n = Number(sig);
        if (!(n > 0 && n < 65)) { setErrno(22); return -1; }
        const dv = new DataView(memory.buffer);
        let v = dv.getBigUint64(Number(s), true);
        const bit = sigBit(n);
        if (c === 'sigaddset') v |= bit;
        else if (c === 'sigdelset') v &= ~bit;
        else return (v & bit) ? 1 : 0;
        dv.setBigUint64(Number(s), v, true);
        return 0;
      };
      case 'sigprocmask': return (how, s, old) => {
        const was = sigMask;
        if (Number(s)) {
          const newMask = new DataView(memory.buffer).getBigUint64(Number(s), true);
          const h = Number(how);
          if (h === 0) sigMask = sigMask | newMask;
          else if (h === 1) sigMask = sigMask & ~newMask;
          else if (h === 2) sigMask = newMask;
          else { setErrno(22); return -1; }
        }
        if (Number(old)) writeI64(old, was);
        drainPending();
        return 0;
      };
      case 'kill': return (pid, sig) => {
        const p = Number(pid), s = Number(sig);
        if (s < 0 || s >= 65) { setErrno(22); return -1; }
        if (p === proc.pid) {
          if (s === 0) return 0;
          return raiseSignal(s);
        }
        const target = sched ? sched.procs.get(p) : null;
        if (!target || target.status === 'exited') {
          if (s === 0) { setErrno(3); return -1; }
          setErrno(3);
          return -1;
        }
        if (s === 0) return 0;
        const ta = target.rt ? (target.rt.sigActions.get(s) || { handler: 0n, mask: 0n, flags: 0 }) : { handler: 0n, mask: 0n, flags: 0 };
        if (ta.handler === 1n) return 0;
        if (ta.handler > 1n) {
          target.rt.sigPending |= sigBit(s);
          if (target.status === 'blocked') target.status = 'ready';
          return 0;
        }
        // default disposition for another process
        if ([17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28].includes(s)) return 0;
        sched.finish(target, 0, s);
        return 0;
      };
      case '__libpy_raise': return (sig) => raiseSignal(Number(sig));
      case 'isatty': return (fd) => {
        const f = Number(fd);
        const obj = fdTable.get(f);
        if (!obj) { setErrno(9); return 0; }
        if (obj.kind === 'pipe') { setErrno(25); return 0; }
        const nf = obj.nodeFd;
        const tty = (nf === 1 && process.stdout.isTTY) || (nf === 2 && process.stderr.isTTY) || (nf === 0 && process.stdin.isTTY);
        if (tty) return 1;
        setErrno(25);
        return 0;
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
      case '__fidx_call': return (addr, ...args) => {
        const name = (meta.cabi || {})[hex(addr)];
        if (!name) {
          const unk = callbacks(proc, { cfunc: '__fidx_unknown' });
          return unk(addr);
        }
        const fn = callbacks(proc, { cfunc: name, name });
        if (!fn) throw new Error(`wasm host: import ${name} is not supported in node`);
        return fn(...args);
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
        const t = m[1];
        if (/^[+-]?inf(inity)?$/i.test(t)) return t[0] === '-' ? -Infinity : Infinity;
        if (/^[+-]?nan$/i.test(t)) return NaN;
        const v = parseFloat(t);
        return Number.isNaN(v) ? NaN : v;
      };
      case 'atof': return (s) => {
        // atof("") is 0 in C, not NaN (parseFloat("") would give NaN)
        const str = readCStr(s);
        const m = /^[\t\n\v\f\r ]*([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan))/i.exec(str);
        if (!m) return 0;
        const t = m[1];
        if (/^[+-]?inf(inity)?$/i.test(t)) return t[0] === '-' ? -Infinity : Infinity;
        if (/^[+-]?nan$/i.test(t)) return NaN;
        return parseFloat(t);
      };
      case 'realpath': return (p, resolved) => realpathCopy(p, resolved);
      case 'readlink': return (p, buf, size) => {
        try {
          const r = Buffer.from(fs.readlinkSync(resolvePathBuf(p)), 'utf8');
          const n = Math.min(r.length, Number(size));
          writeBytes(buf, r.subarray(0, n));
          return BigInt(n);
        } catch (e) { setErrno(e); return -1n; }
      };
      case 'system': return (cmd) => {
        const c = readCStr(cmd);
        if (!c) return 1;
        return signalSystem(c);
      };
      case 'sysconf': return (name) => {
        if (Number(name) === 8) return 4096n;   // _SC_PAGESIZE
        return -1n;
      };
      case 'getrusage': return (who, buf) => {
        try {
          const b = Buffer.alloc(144);
          const rss = Math.max(1024, Math.trunc((process.memoryUsage().rss || 0) / 1024));
          b.writeBigInt64LE(BigInt(rss), 32);
          writeBytes(buf, b);
          return 0;
        } catch (e) { return -1; }
      };
      case '__wasmgen_popen': return (cmd, mode) => {
        const c = readCStr(cmd), m = readCStr(mode) || 'r';
        const fd = nextPopenFd++;
        if (m[0] === 'r') {
          const r = require('child_process').spawnSync(c, { shell: true, encoding: null,
            stdio: ['inherit', 'pipe', 'inherit'], maxBuffer: 1024 * 1024 * 256 });
          popenFds.set(fd, { mode: 'r', buf: r.stdout || Buffer.alloc(0), pos: 0, r: r });
        } else if (m[0] === 'w') {
          popenFds.set(fd, { mode: 'w', cmd: c, chunks: [] });
        } else { setErrno(22); return -1; }
        return fd;
      };
      case '__wasmgen_pclose': return (fd) => {
        const rec = popenFds.get(Number(fd));
        if (!rec) return -1;
        popenFds.delete(Number(fd));
        if (rec.mode === 'r') return waitStatus(rec.r);
        const input = Buffer.concat(rec.chunks);
        const r = require('child_process').spawnSync(rec.cmd || '', { shell: true, input,
          stdio: ['pipe', 'inherit', 'inherit'] });
        return waitStatus(r);
      };
      case 'mmap': return (addr, n, prot, flags, fd, off) => {
        const len = Number(n), fl = Number(flags), of = Number(off);
        const anonymous = fl & 0x20;
        if (len === 0 || (of & 4095) || (fl & 0x10) || ![1, 2].includes(fl & 3)) { setErrno(22); return -1n; }
        if (!anonymous && (fl & 1)) { setErrno(19); return -1n; }
        const size = Math.ceil(len / 4096) * 4096;
        const raw = alloc(size + 4096);
        const p = Math.ceil(raw / 4096) * 4096;
        writeBytes(p, Buffer.alloc(size));
        if (!anonymous) {
          try {
            const obj = fileFd(Number(fd));
            if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1n; }
            const b = Buffer.alloc(len);
            const got = fs.readSync(obj.nodeFd, b, 0, len, of);
            if (got > 0) writeBytes(p, b.subarray(0, got));
          } catch (e) { setErrno(e); return -1n; }
        }
        mmapMaps.set(p, size);
        return BigInt(p);
      };
      case 'munmap': return (addr, n) => {
        const p = Number(addr), size = Math.ceil(Number(n) / 4096) * 4096;
        if (mmapMaps.get(p) !== size) { setErrno(22); return -1; }
        mmapMaps.delete(p);
        return 0;
      };
      case 'ftruncate': return (fd, n) => {
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1; }
        try { fs.ftruncateSync(obj.nodeFd, Number(n)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'fdatasync': return (fd) => {
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1; }
        try {
          if (typeof fs.fdatasyncSync === 'function') fs.fdatasyncSync(obj.nodeFd);
          else fs.fsyncSync(obj.nodeFd);
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'fchmod': return (fd, mode) => {
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1; }
        try { fs.fchmodSync(obj.nodeFd, Number(mode)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'fchown': return (fd, uid, gid) => {
        const obj = fileFd(Number(fd));
        if (!obj) { setErrno(fdTable.has(Number(fd)) ? 29 : 9); return -1; }
        try {
          if (typeof fs.fchownSync === 'function') fs.fchownSync(obj.nodeFd, Number(uid), Number(gid));
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'utimes': return (p, tv) => {
        try {
          const dv = new DataView(memory.buffer);
          const at = Number(dv.getBigInt64(Number(tv), true)) + Number(dv.getBigInt64(Number(tv) + 8, true)) / 1e6;
          const mt = Number(dv.getBigInt64(Number(tv) + 16, true)) + Number(dv.getBigInt64(Number(tv) + 24, true)) / 1e6;
          fs.utimesSync(resolvePathBuf(p), at, mt);
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'utime': return (p, times) => {
        try {
          const dv = new DataView(memory.buffer);
          const at = Number(dv.getBigInt64(Number(times), true));
          const mt = Number(dv.getBigInt64(Number(times) + 8, true));
          fs.utimesSync(resolvePathBuf(p), at, mt);
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'fcntl': return (fd, cmd, arg) => {
        const f = Number(fd), c = Number(cmd);
        if (c === 1778) {            // vos port.c: umask via fcntl(0, 1778, m)
          const old = procUmask;
          procUmask = Number(arg) & 0o777;
          return old;
        }
        if (c === 1777) {            // vos port.c: poll(fd, ms) via fcntl(fd, 1777, ms)
          return pollFd(proc, f, Number(arg));
        }
        if (f < 0 || !fdTable.has(f)) { setErrno(9); return -1; }
        if (c === 5 || c === 6 || c === 7) {   // F_GETLK/F_SETLK/F_SETLKW
          if (c === 5 && Number(arg)) {
            const dv = new DataView(memory.buffer);
            dv.setInt16(Number(arg), 2, true);   // F_UNLCK
          }
          return 0;
        }
        if (c === 1) return fdFlags.get(f) || 0; // F_GETFD
        if (c === 2) { fdFlags.set(f, Number(arg) | 0); return 0; } // F_SETFD
        if (c === 0) { // F_DUPFD
          let n = Math.max(0, Number(arg) || 0);
          while (fdTable.has(n)) n++;
          const obj = fdTable.get(f);
          obj.refs++;
          fdTable.set(n, obj);
          return n;
        }
        if (c === 3) { const obj = fileFd(f); return obj ? obj.flags : 0; } // F_GETFL
        if (c === 4) { const obj = fileFd(f); if (obj) obj.flags = Number(arg) | 0; return 0; } // F_SETFL
        return 0;
      };
      case 'ioctl': return (fd, request, arg) => {
        if (Number(request) !== 0x5413) { setErrno(25); return -1; }
        const f = Number(fd);
        const tty = (f === 1 && process.stdout.isTTY) || (f === 2 && process.stderr.isTTY) || (f === 0 && process.stdin.isTTY);
        if (!tty) { setErrno(25); return -1; }
        const rows = process.stdout.rows || 24, cols = process.stdout.columns || 80;
        const b = Buffer.alloc(8);
        b.writeUInt16LE(rows, 0); b.writeUInt16LE(cols, 2);
        writeBytes(arg, b);
        return 0;
      };
      case 'symlink': return (target, p) => {
        try { fs.symlinkSync(readCStrBuf(target), resolvePathBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'creat': return (p, mode) => {
        try {
          const fd = jsOpen(p, fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_TRUNC, Number(mode) || 0o666);
          return fd;
        } catch (e) { return setErrno(e); }
      };
      case 'opendir': return (p) => {
        try {
          const ents = fs.readdirSync(resolvePathBuf(p), { withFileTypes: true });
          const addr = alloc(280);
          dirState.set(addr, { ents, pos: 0, addr });
          return BigInt(addr);
        } catch (e) { setErrno(e); return 0n; }
      };
      case 'readdir': return (dir) => {
        const st = dirState.get(Number(dir));
        if (!st) { setErrno(9); return 0n; }
        let name, type;
        if (st.pos === 0) { name = '.'; type = 4; }
        else if (st.pos === 1) { name = '..'; type = 4; }
        else {
          const i = st.pos - 2;
          if (i >= st.ents.length) return 0n;
          const e = st.ents[i];
          name = e.name;
          type = e.isSymbolicLink() ? 10 : (e.isDirectory() ? 4 : (e.isFile() ? 8 : 0));
        }
        st.pos++;
        const b = Buffer.alloc(280);
        b.writeBigUInt64LE(0n, 0);
        b.writeBigInt64LE(0n, 8);
        b.writeUInt16LE(280, 16);
        b[18] = type;
        const nb = Buffer.from(name, 'utf8');
        nb.copy(b, 19, 0, Math.min(nb.length, 255));
        b[19 + Math.min(nb.length, 255)] = 0;
        writeBytes(st.addr, b);
        return BigInt(st.addr);
      };
      case 'closedir': return (dir) => {
        if (!dirState.delete(Number(dir))) { setErrno(22); return -1; }
        return 0;
      };
      case 'mkstemp': return (tmpl) => {
        const orig = readCStr(tmpl);
        const s = resolvePath(orig);
        if (!s.endsWith('XXXXXX')) { setErrno(22); return -1; }
        const crypto = require('crypto');
        const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
        for (let attempt = 0; attempt < 1000; attempt++) {
          const rb = crypto.randomBytes(6);
          let suffix = '';
          for (let i = 0; i < 6; i++) suffix += alphabet[rb[i] % alphabet.length];
          const name = s.slice(0, -6) + suffix;
          try {
            const fd = jsOpen(name, fs.constants.O_RDWR | fs.constants.O_CREAT | fs.constants.O_EXCL, 0o600);
            // write back the template with the same prefix (relative stays relative)
            if (fd >= 0) writeBytes(tmpl, Buffer.from(orig.slice(0, -6) + suffix + '\0', 'utf8'));
            return fd;
          } catch (e) {
            if (e && e.code !== 'EEXIST') { return setErrno(e); }
          }
        }
        setErrno(17);
        return -1;
      };
      case 'scalbn': case 'scalbln': case 'scalbnf': case 'scalblnf':
        return (x, e) => Number(x) * Math.pow(2, Number(e));
      case 'perror': return (s) => {
        const err = new DataView(memory.buffer).getInt32(errnoAddr, true);
        const msg = readCStr(cStrerror(err));
        const prefix = Number(s) ? readCStr(s) : '';
        process.stderr.write((prefix ? prefix + ': ' : '') + msg + '\n');
        return undefined;
      };
      default: return null;
    }
  }

  // ---- processes: per-process runtime state, fork/exec/wait and the scheduler
  const progCache = new Map();
  function loadProgramModule(filePath) {
    let real = filePath;
    try { real = fs.realpathSync(filePath); } catch (e) {}
    if (progCache.has(real)) return progCache.get(real);
    const bytes = fs.readFileSync(real);
    const rec = { bytes, meta: readMeta(bytes), module: new WebAssembly.Module(bytes), name: real };
    progCache.set(real, rec);
    return rec;
  }
  function makeImports(p) {
    const imports = { env: {} };
    for (const imp of p.moduleRec.meta.imports) {
      const fn = callbacks(p, imp);
      if (!fn) {
        // Fail when the module is loaded, not only when the import is first
        // called: a missing host function must be visible before any work.
        throw new Error(`wasm host: import ${imp.cfunc || imp.name} is not supported in node`);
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
    return imports;
  }
  function saveRuntime(p) {
    p.rt = {
      meta, memory, exp, scratchBase, scratchOff, errnoAddr, lastErrno, ctimePtr,
      fdFlags, mmapMaps, dirState, fdTable, popenFds, nextPopenFd,
      sigActions, nodeSigHandlers, sigMask, sigPending, sjLive, sjLast,
      atexitFns, strerrorCache, envPtrs, procUmask, cwd, env, addrToName
    };
  }
  function loadRuntime(p) {
    const rt = p.rt;
    meta = rt.meta; memory = rt.memory; exp = rt.exp;
    scratchBase = rt.scratchBase; scratchOff = rt.scratchOff;
    errnoAddr = rt.errnoAddr; lastErrno = rt.lastErrno; ctimePtr = rt.ctimePtr;
    fdFlags = rt.fdFlags; mmapMaps = rt.mmapMaps; dirState = rt.dirState;
    fdTable = rt.fdTable; popenFds = rt.popenFds; nextPopenFd = rt.nextPopenFd;
    sigActions = rt.sigActions; nodeSigHandlers = rt.nodeSigHandlers;
    sigMask = rt.sigMask; sigPending = rt.sigPending;
    sjLive = rt.sjLive; sjLast = rt.sjLast; atexitFns = rt.atexitFns;
    strerrorCache = rt.strerrorCache; envPtrs = rt.envPtrs;
    procUmask = rt.procUmask; cwd = rt.cwd; env = rt.env;
    addrToName = rt.addrToName;
  }
  function buildEntryArgs(p, argvNames, envMap) {
    const entry = meta.entry;
    const einfo = (meta.functions || {})[entry];
    if (!einfo || !einfo.params.length) return [];
    let all = (argvNames || []).slice();
    if (all.length === 0) all = [path.basename(p.moduleRec.name || 'prog')];
    const ptrs = all.map((s) => heapBytes(Buffer.from(s + '\0', 'utf8')));
    ptrs.push(0);
    const vec = heapBytes(Buffer.alloc(ptrs.length * 8));
    const dv = new DataView(memory.buffer);
    for (let i = 0; i < ptrs.length; i++) dv.setBigUint64(vec + i * 8, BigInt(ptrs[i]), true);
    const envs = [...envMap.entries()].map(([k, v]) => k + '=' + v);
    const eptrs = envs.map((s) => heapBytes(Buffer.from(s + '\0', 'utf8')));
    eptrs.push(0);
    const evec = heapBytes(Buffer.alloc(eptrs.length * 8));
    const edv = new DataView(memory.buffer);
    for (let i = 0; i < eptrs.length; i++) edv.setBigUint64(evec + i * 8, BigInt(eptrs[i]), true);
    p.argv = all.slice();
    p.env = new Map(envMap);
    return [BigInt(all.length), BigInt(vec), BigInt(evec)].slice(0, einfo.params.length);
  }
  function initRuntime(p, moduleRec, argvNames, envMap, opts) {
    opts = opts || {};
    p.moduleRec = moduleRec;
    meta = moduleRec.meta;
    addrToName = null;
    const inst = new WebAssembly.Instance(moduleRec.module, makeImports(p));
    exp = inst.exports;
    memory = exp.memory;
    if (!memory) throw new Error('the wasm module does not export memory');
    scratchBase = meta.memory_pages * 65536;
    scratchOff = 0;
    errnoAddr = heapBytes(Buffer.alloc(8));
    lastErrno = 0;
    ctimePtr = 0;
    fdFlags = opts.fdFlags ? new Map(opts.fdFlags) : new Map();
    mmapMaps = new Map();
    dirState = new Map();
    cwd = opts.cwd || '/';
    env = new Map(envMap || []);
    fdTable = new Map();
    if (opts.fdTable) {
      for (const [fd, obj] of opts.fdTable) fdTable.set(fd, obj);
    } else {
      for (const n of [0, 1, 2]) {
        const obj = { kind: 'file', nodeFd: n, pos: null, flags: n === 0 ? 0 : 1, refs: 0 };
        installFdObj(n, obj);
      }
    }
    popenFds = new Map();
    nextPopenFd = 1000;
    sigActions = new Map();
    nodeSigHandlers = new Map();
    sigMask = 0n;
    sigPending = 0n;
    sjLive = new Set();
    sjLast = 0;
    atexitFns = [];
    strerrorCache = new Map();
    envPtrs = new Map();
    procUmask = opts.umask !== undefined ? (Number(opts.umask) & 0o777)
      : (typeof process.umask === 'function' ? process.umask() : 0o022);
    p.cwd = cwd;
    p.entryArgs = buildEntryArgs(p, argvNames, envMap);
    saveRuntime(p);
  }
  function searchPath(p, name, envMap) {
    if (!name) return { error: 2 };
    if (name.indexOf('/') >= 0) {
      let rp = name;
      if (!path.isAbsolute(rp)) rp = path.resolve(p.cwd || '/', rp);
      let st;
      try { st = fs.statSync(rp); } catch (e) { return { error: errnoOf(e) }; }
      if (st.isDirectory()) return { error: 13 };
      if ((st.mode & 0o111) === 0) return { error: 13 };
      try { fs.accessSync(rp, fs.constants.X_OK); } catch (e) { return { error: errnoOf(e) }; }
      return { path: rp };
    }
    const pathenv = envMap.get('PATH') || '/usr/local/bin:/usr/bin:/bin';
    for (const dir of pathenv.split(':')) {
      const cand = path.resolve(dir || '.', name);
      let st;
      try { st = fs.statSync(cand); } catch (e) { continue; }
      if (st.isDirectory() || (st.mode & 0o111) === 0) continue;
      return { path: cand };
    }
    return { error: 2 };
  }
  function findExecModule(p, resolvedPath) {
    const base = path.basename(resolvedPath);
    const dirs = [];
    if (process.env.WASMGEN_PROGDIR) dirs.push(process.env.WASMGEN_PROGDIR);
    if (p.moduleRec && p.moduleRec.name) dirs.push(path.dirname(p.moduleRec.name));
    if (rootModule.name) dirs.push(path.dirname(rootModule.name));
    // A program of its own (e.g. sqlite3.wasm, tcc.wasm, ffmpeg.wasm) wins
    // over the busybox applet of the same name; busybox is the fallback for
    // all applets.
    const cands = [];
    for (const d of dirs) cands.push(path.join(d, base + '.wasm'));
    if (process.env.WASMGEN_BUSYBOX) cands.push(process.env.WASMGEN_BUSYBOX);
    for (const d of dirs) cands.push(path.join(d, 'busybox.wasm'));
    for (const c of cands) {
      if (!c) continue;
      try {
        if (fs.existsSync(c) && fs.statSync(c).isFile()) return loadProgramModule(c);
      } catch (e) {}
    }
    if (p.moduleRec && /^busybox(\.wasm)?$/.test(path.basename(p.moduleRec.name || '')))
      return p.moduleRec;
    return null;
  }
  // A program compiled by tcc inside wasm is a pygen IR ELF in the working
  // directory.  In node we can turn it into wasm on the fly with wasmmat.py
  // when WASMGEN_WASMMAT names it (in the browser vos.js the materializer will
  // be the JS/Pyodide one).  Files outside cwd (e.g. host /usr/bin/ls) are
  // left to findExecModule: they are normally busybox applets.
  const elfCache = new Map();
  function materializeElfModule(resolvedPath) {
    const mat = process.env.WASMGEN_WASMMAT;
    if (!mat) return null;
    try {
      const st = fs.statSync(resolvedPath);
      if (!st.isFile()) return null;
      const cwd = path.resolve(currentProc && currentProc.cwd || process.cwd());
      const abs = path.resolve(resolvedPath);
      if (abs !== cwd && !abs.startsWith(cwd + path.sep)) return null;
      const head = Buffer.alloc(4);
      const fd = fs.openSync(abs, 'r');
      let n = 0;
      try { n = fs.readSync(fd, head, 0, 4, 0); } finally { fs.closeSync(fd); }
      if (n < 4 || head.toString('latin1') !== '\x7fELF') return null;
      const key = abs + ':' + st.mtimeMs + ':' + st.size;
      if (elfCache.has(key)) return elfCache.get(key);
      const out = path.join(os.tmpdir(),
        'wasmgen-elf-' + process.pid + '-' + (elfCache.size + 1) + '.wasm');
      const child = require('child_process');
      const py = process.env.WASMGEN_PYTHON || 'python3';
      const r = child.spawnSync(py, [mat, abs, '-o', out, '--copy-stack'],
        { stdout: 'pipe', stderr: 'pipe', timeout: 180000 });
      if (r.status !== 0) {
        try { process.stderr.write(r.stderr || ''); } catch (e) {}
        elfCache.set(key, null);
        return null;
      }
      const rec = loadProgramModule(out);
      elfCache.set(key, rec);
      return rec;
    } catch (e) {
      return null;
    }
  }
  function startExec(p, file, argv, envMap) {
    const sp = searchPath(p, file, envMap);
    if (sp.error) { setErrno(sp.error); return -1; }
    const elfRec = materializeElfModule(sp.path);
    const mrec = elfRec || findExecModule(p, sp.path);
    if (!mrec) { setErrno(8); return -1; }
    p.pending = {
      kind: 'exec', moduleRec: mrec, path: sp.path, envMap: new Map(envMap),
      argv: (argv && argv.length) ? argv.slice() : [path.basename(sp.path)]
    };
    p.suspend('execing');
    return 0;
  }
  // Send a signal to a wasm process from the host (Ctrl-C).  A handler gets a
  // pending bit and runs when its runtime is loaded again; the default
  // disposition terminates the process (the same rules as kill(2) above).
  function signalProcessFromHost(sc, target, s) {
    if (!target || target.status === 'exited') return;
    const act = (target.rt && target.rt.sigActions)
      ? (target.rt.sigActions.get(s) || { handler: 0n, mask: 0n, flags: 0 })
      : { handler: 0n, mask: 0n, flags: 0 };
    if (act.handler === 1n) return;
    if (act.handler > 1n) {
      target.rt.sigPending |= sigBit(s);
      if (target.status === 'blocked' || target.status === 'ready') target.status = 'ready';
      return;
    }
    if ([17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28].includes(s)) return;
    sc.finish(target, 0, s);
    // If the target was blocked in wait/read/poll, its parent or a relative
    // may now be runnable; the scheduler's wakeAll does that on the next pass.
  }
  // Ctrl-C: signal the foreground job.  Without process groups in the wasm
  // busybox shim, the foreground job is every live child of the root shell
  // (all members of a pipeline); when there is no child, the root gets it.
  function deliverHostSigint(sc) {
    hostSigintPending = false;
    if (!sc) { process.exit(130); return; }
    const root = sc.root;
    const targets = [];
    for (const p of sc.procs.values()) {
      if (p === root || p.status === 'exited') continue;
      // only descendants of the root
      let a = p, child = false;
      while (a) { if (a.parent === root) { child = true; break; } a = a.parent; }
      if (child) targets.push(p);
    }
    if (targets.length === 0 && root && root.status !== 'exited') targets.push(root);
    for (const t of targets) signalProcessFromHost(sc, t, 2);
  }
  function doWaitProc(p, pid, statusPtr, opts) {
    // busybox's SIGCHLD/sigsuspend shim (vos port.c) calls
    // waitpid(-1, &st, 0x1000000). It must sleep until some child changes
    // state and return to the shell so its SIGCHLD handler runs; it must NOT
    // reap the child, otherwise the status is lost.
    const SIGSUSPEND = 0x1000000;
    const oldPending = (p.pending && p.pending.kind === 'wait') ? p.pending : null;
    if (oldPending) p.pending = null;
    if (opts & SIGSUSPEND) {
      if (oldPending && oldPending.sigsuspend) { setErrno(4); return -1; }
      if (sched.hasWaitable(p, pid) || p.children.size === 0) { setErrno(4); return -1; }
      if (!meta.copy_stack) { setErrno(11); return -1; }
      p.pending = { kind: 'wait', sigsuspend: true, canRun: () => sched.hasWaitable(p, pid) };
      p.suspend('blocked');
      return -1;
    }
    const WNOHANG = 1;
    if (pid < -1 || pid === 0) { setErrno(22); return -1; }
    if (sched.hasWaitable(p, pid)) {
      const res = sched.takeWait(p, pid);
      if (res.err) { setErrno(10); return -1; }
      if (res.done) {
        if (Number(statusPtr)) writeI32(Number(statusPtr), res.status);
        return res.pid;
      }
    }
    if (pid > 0) {
      if (!p.children.has(pid)) { setErrno(10); return -1; }   // ECHILD
    } else {
      if (p.children.size === 0) { setErrno(10); return -1; }  // ECHILD
    }
    if (opts & WNOHANG) return 0;
    if (!meta.copy_stack) { setErrno(11); return -1; }         // cannot suspend without copyable stack
    p.pending = { kind: 'wait', canRun: () => sched.hasWaitable(p, pid) };
    p.suspend('blocked');
    return 0;
  }
  // Copy the parent's memory to the child, but only the pages that can
  // differ from the freshly instantiated module: static data, the touched
  // pages of the malloc arena (its page mask is kept by wasm_libc), the
  // live C stack, the live shadow stack and the host scratch arena.
  function copyForkMemory(parProc, srcMem, dstMem, nbytes) {
    const m = (parProc.moduleRec && parProc.moduleRec.meta) || meta;
    const pexp = parProc.exp || exp;
    const PAGE = 65536;
    const ranges = [];
    let heapBase = -1;
    try {
      if (pexp.wasmgen_heap_base && pexp.wasmgen_heap_size &&
          pexp.wasmgen_heap_mask && pexp.wasmgen_heap_mask_len) {
        heapBase = Number(pexp.wasmgen_heap_base());
        const heapSize = Number(pexp.wasmgen_heap_size());
        const maskPtr = Number(pexp.wasmgen_heap_mask());
        const maskLen = Number(pexp.wasmgen_heap_mask_len());
        const mask = new Uint8Array(srcMem.buffer, maskPtr, maskLen);
        const dataEnd = Number(m.data_end || (heapBase + heapSize));
        if (heapBase > 0) ranges.push([0, Math.min(heapBase, nbytes)]);
        let i = 0;
        while (i < maskLen) {
          if (!mask[i]) { i++; continue; }
          let j = i;
          while (j + 1 < maskLen && mask[j + 1]) j++;
          const a = heapBase + i * PAGE;
          const b = Math.min(heapBase + (j + 1) * PAGE, heapBase + heapSize, nbytes);
          if (b > a) ranges.push([a, b]);
          i = j + 1;
        }
        if (dataEnd > heapBase + heapSize)
          ranges.push([heapBase + heapSize, Math.min(dataEnd, nbytes)]);
      }
    } catch (e) { heapBase = -1; }
    if (heapBase < 0) { copyChangedPages(srcMem, dstMem, nbytes); return; }
    let sp = Number(m.stack_limit || 0);
    try { if (pexp.__cs_sp) sp = Math.max(sp, Number(pexp.__cs_sp.value)); } catch (e) {}
    const stackTop = Number(m.stack_top || 0);
    if (stackTop > sp) ranges.push([sp, Math.min(stackTop, nbytes)]);
    if (m.copy_stack) {
      const csBase = Number(m.copy_stack.base);
      let csTop = csBase;
      try { if (pexp.__cs_top) csTop = Number(pexp.__cs_top.value); } catch (e) {}
      if (csTop > csBase) ranges.push([csBase, Math.min(csTop, nbytes)]);
    }
    const sb = parProc.rt ? parProc.rt.scratchBase : scratchBase;
    const so = parProc.rt ? parProc.rt.scratchOff : scratchOff;
    if (so > 0) ranges.push([sb, Math.min(sb + so, nbytes)]);
    const pageSet = new Set();
    for (const [a0, b0] of ranges) {
      if (b0 <= a0) continue;
      const a = Math.max(0, Math.floor(a0 / PAGE) * PAGE);
      const b = Math.min(nbytes, Math.ceil(b0 / PAGE) * PAGE);
      for (let off = a; off < b; off += PAGE) pageSet.add(off);
    }
    const src = Buffer.from(srcMem.buffer, 0, nbytes);
    const dst = Buffer.from(dstMem.buffer, 0, nbytes);
    for (const off of pageSet) {
      const end = Math.min(off + PAGE, nbytes);
      const a = src.subarray(off, end), b = dst.subarray(off, end);
      if (!a.equals(b)) a.copy(b);
    }
  }
  function completeFork(p) {
    saveRuntime(p);
    const par = p.rt;
    const pid = sched.allocatePid();
    const child = new Process(sched, pid, p.pid, p.moduleRec);
    child.parent = p;
    child.cwd = par.cwd;
    child.argv = p.argv.slice();
    child.env = new Map(par.env);
    child.entryArgs = p.entryArgs.slice();
    const inst = new WebAssembly.Instance(p.moduleRec.module, makeImports(child));
    const cexp = inst.exports;
    const cmem = cexp.memory;
    if (!cmem) throw new Error('the wasm module does not export memory');
    const pmem = par.memory;
    const needBytes = pmem.buffer.byteLength;
    if (cmem.buffer.byteLength < needBytes)
      cmem.grow(Math.ceil((needBytes - cmem.buffer.byteLength) / 65536));
    copyForkMemory(p, pmem, cmem, needBytes);
    for (const name of Object.keys(par.exp)) {
      const pg = par.exp[name], cg = cexp[name];
      if (pg instanceof WebAssembly.Global && cg instanceof WebAssembly.Global) {
        try { cg.value = pg.value; } catch (e) {}
      }
    }
    const cfd = new Map();
    for (const [fd, obj] of par.fdTable) { obj.refs++; cfd.set(fd, obj); }
    child.rt = {
      meta: par.meta, memory: cmem, exp: cexp,
      scratchBase: par.scratchBase, scratchOff: par.scratchOff,
      errnoAddr: par.errnoAddr, lastErrno: par.lastErrno, ctimePtr: par.ctimePtr,
      fdFlags: new Map(par.fdFlags), mmapMaps: new Map(par.mmapMaps),
      dirState: new Map(par.dirState), fdTable: cfd,
      popenFds: new Map(par.popenFds), nextPopenFd: par.nextPopenFd,
      sigActions: new Map(par.sigActions), nodeSigHandlers: new Map(),
      sigMask: par.sigMask, sigPending: par.sigPending,
      sjLive: new Set(par.sjLive), sjLast: par.sjLast,
      atexitFns: par.atexitFns.slice(), strerrorCache: new Map(par.strerrorCache),
      envPtrs: new Map(), procUmask: par.procUmask,
      cwd: par.cwd, env: new Map(par.env), addrToName: par.addrToName
    };
    child.fresh = false;
    child.resuming = true;
    child.pending = { kind: 'fork', role: 'child' };
    child.status = 'ready';
    p.pending = { kind: 'fork', role: 'parent', pid };
    p.resuming = true;
    p.status = 'ready';
    sched.addChild(child);
  }
  function completeExec(p) {
    const pend = p.pending;
    p.pending = null;
    if (!pend || pend.kind !== 'exec') throw new Error('wasm host: completeExec without exec');
    const old = p.rt;
    const oldFdTable = old.fdTable;
    const oldFdFlags = old.fdFlags;
    for (const [fd, flags] of [...oldFdFlags]) {
      if (flags & 1) {            // FD_CLOEXEC
        const obj = oldFdTable.get(fd);
        oldFdTable.delete(fd);
        oldFdFlags.delete(fd);
        if (obj) dropFdRef(obj);
      }
    }
    for (const fd of [...oldFdTable.keys()]) {
      if (popenFds && popenFds.has(fd)) { oldFdTable.delete(fd); }
    }
    initRuntime(p, pend.moduleRec, pend.argv, pend.envMap,
      { fdTable: oldFdTable, fdFlags: oldFdFlags, cwd: old.cwd, umask: old.procUmask });
    p.fresh = true;
    p.resuming = false;
    p.status = 'ready';
  }
  function runProcess(p) {
    currentProc = p;
    loadRuntime(p);
    p.resuming = false;
    try {
      // deliver signals received while this process was blocked
      if (!p.fresh && sigPending !== 0n) {
        if (meta.copy_stack && exp.__cs_suspend) exp.__cs_suspend.value = 0n;
        drainPending();
        if (p.status !== 'running') return;  // a handler exited or suspended the process
        if (p.pending) { /* still suspended; replay the blocked call */ }
      }
      let r;
      if (p.fresh) {
        p.fresh = false;
        if (meta.copy_stack && exp.__cs_top) {
          exp.__cs_top.value = BigInt(meta.copy_stack.base);
          if (exp.__cs_cur) exp.__cs_cur.value = 0n;
          if (exp.__cs_suspend) exp.__cs_suspend.value = 0n;
        }
        const entry = meta.entry;
        if (!exp[entry]) throw new Error(`entry ${entry} is not exported`);
        r = exp[entry](...p.entryArgs);
      } else {
        if (meta.copy_stack) {
          if (exp.__cs_cur) exp.__cs_cur.value = BigInt(meta.copy_stack.base);
          if (exp.__cs_suspend) exp.__cs_suspend.value = 0n;
        }
        const entry = meta.entry;
        if (!exp[entry]) throw new Error(`entry ${entry} is not exported`);
        r = exp[entry](...p.entryArgs);
      }
      if (p.resuming) return;       // suspended inside fork/exec/blocking call
      if (meta.atexit && exp[meta.atexit]) exp[meta.atexit]();
      const code = r === undefined ? 0 : Number(BigInt.asIntN(64, BigInt(r))) & 0xff;
      sched.finish(p, code, 0);
    } catch (e) {
      if (e instanceof ExitError) sched.finish(p, e.code, 0);
      else if (e instanceof TerminateError) sched.finish(p, 0, e.signal);
      else {
        process.stderr.write(String(e && e.stack || e) + '\n');
        sched.finish(p, 1, 0);
      }
    } finally {
      saveRuntime(p);
    }
  }
  function hex(v) { return '0x' + BigInt.asUintN(64, BigInt(v)).toString(16); }

  const host = {
    runProcess: (p) => runProcess(p),
    // Called by the scheduler only when every process is blocked.  In an
    // interactive run it waits in short real-time slices so node can deliver
    // a terminal SIGINT; in batch runs it returns at once and virtual time
    // (sleep/timers) advances as before.
    onIdle: (sc) => {
      if (hostSigintPending) {
        deliverHostSigint(sc);
        return Promise.resolve();
      }
      if (!interactiveMode) return null;
      let next = null;
      for (const p of sc.procs.values()) {
        if (p.status !== 'blocked' || !p.pending) continue;
        if (p.pending.wakeAt !== undefined && (next === null || p.pending.wakeAt < next))
          next = p.pending.wakeAt;
      }
      if (next === null) return null;
      const diff = next - sc.clockMs;
      if (diff <= 0) return null;
      return new Promise((resolve) => {
        const t0 = Date.now();
        const wake = () => {
          clearTimeout(timer);
          if (idleWake === wake) idleWake = null;
          // Pace virtual time by real time while interactive, so sleep(n)
          // really sleeps and Ctrl-C has time to arrive.
          const elapsed = Date.now() - t0;
          sc.clockMs += Math.min(elapsed, diff);
          resolve();
        };
        const timer = setTimeout(wake, Math.min(diff, 20));
        idleWake = wake;
      });
    },
    closeAllFds: (p) => {
      const rt = p.rt;
      if (!rt || !rt.fdTable) return;
      for (const [fd, obj] of [...rt.fdTable]) {
        rt.fdTable.delete(fd);
        if (rt.fdFlags) rt.fdFlags.delete(fd);
        dropFdRef(obj);
      }
    },
    completeFork: (p) => completeFork(p),
    completeExec: (p) => completeExec(p),
    childExited: (child) => {
      const par = child.parent;
      const rt = par && par.rt;
      if (!rt || !rt.sigActions) return;
      const act = rt.sigActions.get(17) || { handler: 0n };
      // SIGCHLD default action is "ignore"; only a real handler cares.
      if (act.handler > 1n) rt.sigPending = (rt.sigPending || 0n) | sigBit(17);
    }
  };
  sched = new Scheduler(host);
  const rootEnv = new Map(Object.entries(process.env));
  const rootArgv = [path.basename(wasmPath)].concat(progArgs);
  const rootProc = new Process(sched, process.pid, process.ppid || 1, rootModule);
  sched.addRoot(rootProc);
  initRuntime(rootProc, rootModule, rootArgv, rootEnv, { cwd: process.cwd() });
  interactiveMode = !!(process.stdin.isTTY) || process.env.WASMGEN_INTERACTIVE === '1';
  // Ctrl-C (SIGINT) at a terminal: node delivers it to this single process;
  // the host turns it into SIGINT for the foreground wasm job when the
  // scheduler yields between slices.  In a non-interactive run SIGINT keeps
  // node's default action, so the process really dies with signal 2 (as a
  // native program does, and as signals_check.py expects).
  if (interactiveMode) {
    process.on('SIGINT', () => {
      hostSigintPending = true;
      if (idleWake) idleWake();
    });
  }
  sched.runAsync().then((code) => { process.exitCode = code; },
    (e) => { console.error(e && e.stack || e); process.exit(1); });
}

main();
