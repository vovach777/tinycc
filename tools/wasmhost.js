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
  let lastErrno = 0;
  let ctimePtr = 0;
  const fdFlags = new Map();
  const mmapMaps = new Map();
  const dirState = new Map();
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

  const fds = new Map();   // node fd -> { nodeFd, pos, refs } for opened descriptors
  const fdAlias = new Map();   // logical fd -> shared state (dup/dup2)

  function stateOf(fd) {
    if (fdAlias.has(fd)) return fdAlias.get(fd);
    if (fds.has(fd)) return fds.get(fd);
    return null;
  }

  function resolveFd(fd) {
    const st = stateOf(fd);
    return st ? st.nodeFd : fd;
  }

  function fdPosition(fd) {
    const st = stateOf(fd);
    return st ? st.pos : null;
  }

  function newFdState(nodeFd, pos, refs) {
    return { nodeFd, pos, refs };
  }

  function dropFdRef(st) {
    if (!st || st.refs === undefined) return;
    st.refs--;
    if (st.refs <= 0 && st.nodeFd > 2) {
      try { fs.closeSync(st.nodeFd); } catch (e) {}
    }
  }

  function jsOpen(p, flags, mode) {
    try {
      const fd = fs.openSync(p, flags, mode || 0o666);
      // seekable descriptors keep their position here, so lseek() works
      fds.set(fd, newFdState(fd, 0, 1));
      return fd;
    } catch (e) { return setErrno(e); }
  }
  function jsRead(fd, buf, off, len) {
    const st = stateOf(fd);
    const nf = st ? st.nodeFd : fd;
    const pos = st ? st.pos : null;
    try {
      if (pos === null) return fs.readSync(nf, buf, off, len, null);
      const n = fs.readSync(nf, buf, off, len, pos);
      if (n > 0 && st) st.pos = pos + n;
      return n;
    } catch (e) { return setErrno(e); }
  }
  function jsWrite(fd, buf, off, len) {
    const st = stateOf(fd);
    const nf = st ? st.nodeFd : fd;
    const pos = st ? st.pos : null;
    try {
      if (pos === null) return fs.writeSync(nf, buf, off, len, null);
      const n = fs.writeSync(nf, buf, off, len, pos);
      if (n > 0 && st) st.pos = pos + n;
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

  function realpathCopy(p, resolved) {
    try {
      const rp = fs.realpathSync(readCStrBuf(p));
      const b = Buffer.from(rp + '\0', 'utf8');
      const dst = Number(resolved) ? Number(resolved) : alloc(b.length);
      writeBytes(dst, b);
      return BigInt(dst);
    } catch (e) { setErrno(e); return 0n; }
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
        msg = util.getSystemErrorMessage(-Math.abs(code));
        if (msg) msg = msg.charAt(0).toUpperCase() + msg.slice(1);
      } catch (e) { msg = null; }
      if (!msg) msg = 'Unknown error ' + code;
      strerrorCache.set(code, putCStr(msg));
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
  const popenFds = new Map();
  let nextPopenFd = 1000;
  function waitStatus(r) {
    if (r.status !== null && r.status !== undefined) return (r.status & 0xff) << 8;
    if (r.signal) return (os.constants.signals[r.signal] || 1) & 0x7f;
    return 127 << 8;
  }
  function shQuote(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'"; }

  // ---- signals: dispositions, masks, pending set, synchronous delivery
  const SA_RESTART = 0x10000000, SA_NODEFER = 0x40000000, SA_RESETHAND = 0x80000000;
  const sigActions = new Map();          // sig -> {handler: BigInt, mask: BigInt, flags: number}
  const nodeSigHandlers = new Map();     // sig -> listener, while the OS needs one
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
        const f = Number(fd);
        if (popenFds.has(f)) { popenFds.delete(f); return 0; }
        if (fdAlias.has(f)) {
          const st = fdAlias.get(f);
          fdAlias.delete(f);
          dropFdRef(st);
          return 0;
        }
        if (fds.has(f)) {
          const st = fds.get(f);
          fds.delete(f);
          dropFdRef(st);
          return 0;
        }
        try { fs.closeSync(f); return 0; }
        catch (e) { return setErrno(e); }
      };
      case 'read': return (fd, buf, n) => {
        const len = Number(n);
        if (!len) return 0n;
        const rec = popenFds.get(Number(fd));
        if (rec) {
          const avail = rec.buf ? rec.buf.length - rec.pos : 0;
          if (avail <= 0) return 0n;
          const take = Math.min(len, avail);
          writeBytes(buf, rec.buf.subarray(rec.pos, rec.pos + take));
          rec.pos += take;
          return BigInt(take);
        }
        const b = Buffer.alloc(len);
        const r = jsRead(Number(fd), b, 0, len);
        if (r < 0) return -1n;
        if (r > 0) writeBytes(buf, b.subarray(0, r));
        return BigInt(r);
      };
      case 'write': return (fd, buf, n) => {
        const len = Number(n);
        if (!len) return 0n;
        const f = Number(fd);
        const b = Buffer.from(new Uint8Array(memory.buffer, Number(buf), len));
        const rec = popenFds.get(f);
        if (rec) {
          if (rec.mode !== 'w') { setErrno(9); return -1n; }
          rec.chunks.push(b);
          return BigInt(len);
        }
        const r = jsWrite(f, b, 0, len);
        if (r < 0 && lastErrno === 32) raiseSignal(13);
        return BigInt(r);
      };
      case 'lseek': return (fd, off, whence) => {
        const logical = Number(fd);
        const f = resolveFd(logical);
        let info = stateOf(logical);
        try {
          if (!info) {
            try { fs.fstatSync(f); } catch (e) { return -1n; }
            info = newFdState(f, 0, 1);
            fdAlias.set(logical, info);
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
          const r = fs.readSync(resolveFd(Number(fd)), b, 0, len, Number(off));
          if (r > 0) writeBytes(buf, b.subarray(0, r));
          return BigInt(r);
        } catch (e) { setErrno(e); return -1n; }
      };
      case 'pwrite': return (fd, buf, n, off) => {
        const len = Number(n);
        const b = Buffer.from(new Uint8Array(memory.buffer, Number(buf), len));
        try { return BigInt(fs.writeSync(resolveFd(Number(fd)), b, 0, len, Number(off))); }
        catch (e) { setErrno(e); return -1n; }
      };
      case 'fstat': case 'fstat64': return (fd, buf) => {
        try { putStat(buf, fs.fstatSync(resolveFd(Number(fd)))); return 0; }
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
        try { process.chdir(readCStr(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'getenv': return (p) => cEnvPointer(readCStr(p));
      case 'getpid': return () => process.pid;
      case 'getppid': return () => process.ppid;
      case 'getuid': return () => (typeof process.getuid === 'function' ? process.getuid() : 1000);
      case 'geteuid': return () => (typeof process.geteuid === 'function' ? process.geteuid() : 1000);
      case 'getgid': return () => (typeof process.getgid === 'function' ? process.getgid() : 1000);
      case 'getpwuid': return (uid) => {
        let u;
        try { u = os.userInfo(); } catch (e) { u = { username: 'user', uid: 1000, gid: 1000, homedir: '/', shell: '/bin/sh' }; }
        if (Number(uid) !== (typeof process.getuid === 'function' ? process.getuid() : u.uid)) return 0n;
        const p = alloc(48);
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
        const p = alloc(64);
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
        return BigInt(putCStr(s));
      };
      case 'ctime': return (tp) => {
        const sec = Number(new DataView(memory.buffer).getBigInt64(Number(tp), true));
        const d = new Date(sec * 1000);
        const s = `${DAY_S[d.getDay()]} ${MON_S[d.getMonth()]} ${pad(d.getDate(), 2, ' ')} ` +
          `${pad(d.getHours(), 2)}:${pad(d.getMinutes(), 2)}:${pad(d.getSeconds(), 2)} ${pad(d.getFullYear(), 4)}\n`;
        if (!ctimePtr) ctimePtr = alloc(Buffer.byteLength(s) + 1);
        writeBytes(ctimePtr, Buffer.from(s + '\0', 'utf8'));
        return BigInt(ctimePtr);
      };
      case 'dup': return (fd) => {
        const o = Number(fd);
        let n = 1000;
        while (stateOf(n)) n++;
        const st = stateOf(o) || newFdState(o, null, 0);
        st.refs++;
        fdAlias.set(n, st);
        return n;
      };
      case 'dup2': return (oldfd, newfd) => {
        const o = Number(oldfd), n = Number(newfd);
        if (o === n) return n;
        const st = stateOf(o) || newFdState(o, null, 0);
        if (fdAlias.has(n)) dropFdRef(fdAlias.get(n));
        else if (fds.has(n)) dropFdRef(fds.get(n));
        st.refs++;
        fdAlias.set(n, st);
        return n;
      };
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
      case 'frexpf': return (x, ep) => Math.fround(callbacks({ cfunc: 'frexp' })(Number(x), ep));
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
        if (ms > 0) {
          try {
            const sab = new SharedArrayBuffer(4);
            Atomics.wait(new Int32Array(sab), 0, 0, ms);
          } catch (e) {}
        }
        if (Number(rem)) { writeI64(rem, 0); writeI64(Number(rem) + 8, 0); }
        return 0;
      };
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
        if (s === 0) return 0;
        if (s < 0 || s >= 65) { setErrno(22); return -1; }
        if (p === process.pid) return raiseSignal(s);
        try { process.kill(p, s); return 0; }
        catch (e) { setErrno(e); return -1; }
      };
      case '__libpy_raise': return (sig) => raiseSignal(Number(sig));
      case 'isatty': return (fd) => {
        const f = Number(fd);
        const tty = (f === 1 && process.stdout.isTTY) || (f === 2 && process.stderr.isTTY) || (f === 0 && process.stdin.isTTY);
        if (tty) return 1;
        try { fs.fstatSync(f); setErrno(25); return 0; }
        catch (e) { setErrno(e); return 0; }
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
          const unk = callbacks({ cfunc: '__fidx_unknown' });
          return unk(addr);
        }
        const fn = callbacks({ cfunc: name, name });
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
            const b = Buffer.alloc(len);
            const got = fs.readSync(Number(fd), b, 0, len, of);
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
        try { fs.ftruncateSync(Number(fd), Number(n)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'fdatasync': return (fd) => {
        try {
          if (typeof fs.fdatasyncSync === 'function') fs.fdatasyncSync(Number(fd));
          else fs.fsyncSync(Number(fd));
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'fchmod': return (fd, mode) => {
        try { fs.fchmodSync(Number(fd), Number(mode)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'utimes': return (p, tv) => {
        try {
          const dv = new DataView(memory.buffer);
          const at = Number(dv.getBigInt64(Number(tv), true)) + Number(dv.getBigInt64(Number(tv) + 8, true)) / 1e6;
          const mt = Number(dv.getBigInt64(Number(tv) + 16, true)) + Number(dv.getBigInt64(Number(tv) + 24, true)) / 1e6;
          fs.utimesSync(readCStrBuf(p), at, mt);
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'utime': return (p, times) => {
        try {
          const dv = new DataView(memory.buffer);
          const at = Number(dv.getBigInt64(Number(times), true));
          const mt = Number(dv.getBigInt64(Number(times) + 8, true));
          fs.utimesSync(readCStrBuf(p), at, mt);
          return 0;
        } catch (e) { return setErrno(e); }
      };
      case 'fcntl': return (fd, cmd, arg) => {
        const f = Number(fd), c = Number(cmd);
        if (f < 0) { setErrno(9); return -1; }
        if (c === 5 || c === 6 || c === 7) {   // F_GETLK/F_SETLK/F_SETLKW
          if (c === 5 && Number(arg)) {
            const dv = new DataView(memory.buffer);
            dv.setInt16(Number(arg), 2, true);   // F_UNLCK
          }
          return 0;
        }
        if (c === 1) return fdFlags.get(f) || 0; // F_GETFD
        if (c === 2) { fdFlags.set(f, Number(arg) | 0); return 0; } // F_SETFD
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
        try { fs.symlinkSync(readCStrBuf(target), readCStrBuf(p)); return 0; } catch (e) { return setErrno(e); }
      };
      case 'creat': return (p, mode) => {
        try {
          const fd = fs.openSync(readCStrBuf(p), fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_TRUNC, Number(mode) || 0o666);
          fds.set(fd, newFdState(fd, 0, 1));
          return fd;
        } catch (e) { return setErrno(e); }
      };
      case 'opendir': return (p) => {
        try {
          const ents = fs.readdirSync(readCStrBuf(p), { withFileTypes: true });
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
        const s = readCStr(tmpl);
        if (!s.endsWith('XXXXXX')) { setErrno(22); return -1; }
        const crypto = require('crypto');
        const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
        for (let attempt = 0; attempt < 1000; attempt++) {
          const rb = crypto.randomBytes(6);
          let name = s.slice(0, -6);
          for (let i = 0; i < 6; i++) name += alphabet[rb[i] % alphabet.length];
          try {
            const fd = fs.openSync(name, fs.constants.O_RDWR | fs.constants.O_CREAT | fs.constants.O_EXCL, 0o600);
            fds.set(fd, newFdState(fd, 0, 1));
            writeBytes(tmpl, Buffer.from(name + '\0', 'utf8'));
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
    const envs = Object.keys(process.env).map((k) => k + '=' + process.env[k]);
    const eptrs = envs.map((s) => putBytes(Buffer.from(s + '\0', 'utf8')));
    eptrs.push(0);
    const evec = alloc(eptrs.length * 8);
    const edv = new DataView(memory.buffer);
    for (let i = 0; i < eptrs.length; i++) edv.setBigUint64(evec + i * 8, BigInt(eptrs[i]), true);
    args = [BigInt(all.length), BigInt(vec), BigInt(evec)].slice(0, einfo.params.length);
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
