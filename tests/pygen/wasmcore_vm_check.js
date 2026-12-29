#!/usr/bin/env node
// Check that the host core (tools/wasmcore.js + tools/wasmproc.js) runs inside
// a bare vm context without any node globals, with an in-memory filesystem.
// It runs busybox sh for the first four shell scenarios, a sqlite3 database
// file, and tcc -c byte for byte against py-tcc.
//
// Usage: node wasmcore_vm_check.js --busybox busybox.wasm --sqlite3 sqlite3.wasm
//          --tcc tcc.wasm --pytcc tinycc/py-tcc

'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const os = require('os');
const crypto = require('crypto');
const util = require('util');
const child_process = require('child_process');

function arg(name, def) {
  const i = process.argv.indexOf('--' + name);
  if (i < 0) return def;
  return process.argv[i + 1];
}

const busyboxBytes = new Uint8Array(fs.readFileSync(arg('busybox')));
const busyboxYieldBytes = new Uint8Array(fs.readFileSync(arg('busybox-yield', arg('busybox'))));
const sqliteBytes = new Uint8Array(fs.readFileSync(arg('sqlite3')));
const tccBytes = new Uint8Array(fs.readFileSync(arg('tcc')));
const pytcc = arg('pytcc');
const toolsDir = path.resolve(__dirname, '..', '..', 'tools');
const wasmprocSrc = fs.readFileSync(path.join(toolsDir, 'wasmproc.js'), 'utf8');
const wasmtermSrc = fs.readFileSync(path.join(toolsDir, 'wasmterm.js'), 'utf8');
const wasmcoreSrc = fs.readFileSync(path.join(toolsDir, 'wasmcore.js'), 'utf8');

const APPLETS = new Set([
  '[', '[[', 'ash', 'awk', 'base64', 'basename', 'cat', 'chmod', 'cksum', 'cmp',
  'comm', 'cp', 'cut', 'date', 'dd', 'diff', 'dirname', 'du', 'echo', 'env',
  'expr', 'false', 'find', 'fold', 'grep', 'head', 'hexdump', 'id', 'kill',
  'ln', 'ls', 'md5sum', 'mkdir', 'mktemp', 'mv', 'nl', 'od', 'paste', 'printf',
  'pwd', 'readlink', 'realpath', 'rm', 'rmdir', 'sed', 'seq', 'sh', 'sha1sum',
  'sha256sum', 'sha512sum', 'sleep', 'sort', 'split', 'stat', 'strings', 'tail',
  'tar', 'tee', 'test', 'timeout', 'touch', 'tr', 'true', 'uname', 'uniq',
  'usleep', 'wc', 'which', 'xargs', 'xxd', 'yes', 'stty', 'vi', 'less'
]);

const S_IFREG = 0o100000, S_IFDIR = 0o040000, S_IFLNK = 0o120000, S_IFCHR = 0o020000;
function fail(code) { const e = new Error(code); e.code = code; throw e; }
function norm(p) {
  p = String(p);
  if (!p.startsWith('/')) p = '/work/' + p;
  return path.posix.resolve('/', p);
}

class MemoryFs {
  constructor() {
    this.files = new Map();
    this.ino = 1;
    this.mkdirp('/');
    this.mkdirp('/bin');
    this.mkdirp('/tmp');
    this.mkdirp('/dev');
    this.mkdirp('/work');
    this.put('/bin/sh', new Uint8Array(0), 0o755);
    this.put('/bin/sqlite3', new Uint8Array(0), 0o755);
    this.put('/bin/tcc', new Uint8Array(0), 0o755);
    this.add('/dev/null', { type: 'chr', mode: S_IFCHR | 0o666, data: new Uint8Array(0), ino: this.ino++ });
    this.add('/dev/zero', { type: 'chr', mode: S_IFCHR | 0o666, data: new Uint8Array(0), ino: this.ino++ });
  }
  add(p, e) {
    const t = Date.now();
    e.atimeMs = e.mtimeMs = e.ctimeMs = t;
    if (e.data === undefined) e.data = new Uint8Array(0);
    this.files.set(norm(p), e);
    return e;
  }
  mkdirp(p) {
    p = norm(p);
    if (p === '/') {
      if (!this.files.has('/'))
        this.add('/', { type: 'dir', mode: S_IFDIR | 0o755, data: new Uint8Array(0), ino: this.ino++ });
      return;
    }
    const segs = p.split('/').filter(Boolean);
    let cur = '';
    for (const s of segs) {
      cur += '/' + s;
      if (!this.files.has(cur)) this.add(cur, { type: 'dir', mode: S_IFDIR | 0o755, data: new Uint8Array(0), ino: this.ino++ });
    }
  }
  put(p, data, mode) {
    return this.add(p, { type: 'file', mode: S_IFREG | ((mode === undefined ? 0o644 : mode) & 0o7777),
      data: Uint8Array.from(data), ino: this.ino++ });
  }
  resolve(p, depth) {
    depth = depth || 0;
    if (depth > 16) fail('ELOOP');
    p = norm(p);
    if (p === '/') return p;
    const segs = p.split('/').filter(Boolean);
    let cur = '';
    for (let i = 0; i < segs.length; i++) {
      cur += '/' + segs[i];
      const e = this.files.get(cur);
      if (e && e.type === 'symlink') {
        let target = e.target;
        if (!target.startsWith('/')) target = path.posix.dirname(cur) + '/' + target;
        const rest = segs.slice(i + 1).join('/');
        return this.resolve(target + (rest ? '/' + rest : ''), depth + 1);
      }
    }
    return p;
  }
  get(p, follow) {
    return this.files.get(follow === false ? norm(p) : this.resolve(p));
  }
  statObj(e) {
    const size = e.type === 'file' ? e.data.length
      : (e.type === 'symlink' ? e.target.length : (e.type === 'dir' ? 4096 : 0));
    return {
      dev: 1, ino: e.ino, mode: e.mode, nlink: 1, uid: 1000, gid: 1000, rdev: 0,
      size, blksize: 4096, blocks: Math.ceil(size / 512),
      atimeMs: e.atimeMs, mtimeMs: e.mtimeMs, ctimeMs: e.ctimeMs,
      isFile: () => e.type === 'file',
      isDirectory: () => e.type === 'dir',
      isSymbolicLink: () => e.type === 'symlink',
      isCharacterDevice: () => e.type === 'chr'
    };
  }
  parentOk(p) {
    const par = path.posix.dirname(p);
    const pe = this.files.get(par);
    if (!pe) fail('ENOENT');
    if (pe.type !== 'dir') fail('ENOTDIR');
  }
  readdir(p) {
    p = this.resolve(p);
    const e = this.files.get(p);
    if (!e) fail('ENOENT');
    if (e.type !== 'dir') fail('ENOTDIR');
    const names = new Set();
    for (const k of this.files.keys()) {
      if (k === p) continue;
      if (path.posix.dirname(k) === p) names.add(path.posix.basename(k));
    }
    return [...names].sort().map((name) => {
      const ne = this.files.get(path.posix.join(p, name));
      return {
        name,
        isFile: () => ne.type === 'file',
        isDirectory: () => ne.type === 'dir',
        isSymbolicLink: () => ne.type === 'symlink'
      };
    });
  }
}

function makeHost(mem, programMap, io, extra) {
  extra = extra || {};
  const fds = new Map();
  let nextFd = 10;
  function alloc(obj) { const fd = nextFd++; fds.set(fd, obj); return fd; }
  function getFd(fd) {
    const o = fds.get(fd);
    if (!o) fail('EBADF');
    return o;
  }
  function readStdin(buf, off, len) {
    const avail = io.stdin.length - io.stdinPos;
    if (avail <= 0) return 0;
    const n = Math.min(len, avail);
    for (let i = 0; i < n; i++) buf[off + i] = io.stdin[io.stdinPos + i];
    io.stdinPos += n;
    return n;
  }
  function reader(fd, buf, off, len, pos) {
    if (fd === 0) return readStdin(buf, off, len);
    if (fd === 1 || fd === 2) fail('EBADF');
    const o = getFd(fd);
    if (o.kind === 'stdout' || o.kind === 'stderr') fail('EBADF');
    if (o.kind === 'null') return 0;
    if (o.kind === 'zero') {
      for (let i = 0; i < len; i++) buf[off + i] = 0;
      return len;
    }
    if (o.kind === 'stdin') return readStdin(buf, off, len);
    const e = mem.get(o.path);
    if (!e || e.type !== 'file') fail('EBADF');
    const start = (pos === undefined || pos === null) ? o.pos : pos;
    if (start >= e.data.length) return 0;
    const n = Math.min(len, e.data.length - start);
    for (let i = 0; i < n; i++) buf[off + i] = e.data[start + i];
    if (pos === undefined || pos === null) o.pos = start + n;
    return n;
  }
  function writer(fd, buf, off, len, pos) {
    if (fd === 1 || fd === 2) {
      const dst = fd === 1 ? io.stdout : io.stderr;
      for (let i = 0; i < len; i++) dst.push(buf[off + i]);
      return len;
    }
    if (fd === 0) fail('EBADF');
    const o = getFd(fd);
    if (o.kind === 'stdin') fail('EBADF');
    if (o.kind === 'null') return len;
    if (o.kind === 'stdout' || o.kind === 'stderr') {
      const dst = o.kind === 'stdout' ? io.stdout : io.stderr;
      for (let i = 0; i < len; i++) dst.push(buf[off + i]);
      return len;
    }
    const e = mem.get(o.path);
    if (!e || e.type !== 'file') fail('EBADF');
    const start = (pos === undefined || pos === null)
      ? ((o.flags & 0o2000) ? e.data.length : o.pos) : pos;
    const need = start + len;
    if (need > e.data.length) {
      const nd = new Uint8Array(need);
      nd.set(e.data);
      e.data = nd;
    }
    for (let i = 0; i < len; i++) e.data[start + i] = buf[off + i];
    if (pos === undefined || pos === null) o.pos = start + len;
    e.mtimeMs = Date.now();
    return len;
  }
  const host = {
    open(p, flags, mode) {
      p = mem.resolve(p);
      if (p === '/dev/null') return alloc({ kind: 'null' });
      if (p === '/dev/zero') return alloc({ kind: 'zero' });
      let e = mem.files.get(p);
      const create = !!(flags & 0o100), excl = !!(flags & 0o200), trunc = !!(flags & 0o1000);
      if (!e) {
        if (!create) fail('ENOENT');
        mem.parentOk(p);
        e = mem.put(p, new Uint8Array(0), (mode || 0o666) & 0o777);
      } else if (excl && create) fail('EEXIST');
      if (e.type === 'dir') fail('EISDIR');
      if (trunc && ((flags & 3) !== 0)) { e.data = new Uint8Array(0); e.mtimeMs = Date.now(); }
      return alloc({ kind: 'file', path: p, pos: 0, flags: flags || 0 });
    },
    close(fd) { if (fd === 0 || fd === 1 || fd === 2) return 0; if (!fds.has(fd)) fail('EBADF'); fds.delete(fd); return 0; },
    read: reader,
    write: writer,
    fstat(fd) {
      if (fd === 0 || fd === 1 || fd === 2) {
        const t = Date.now();
        return { dev: 1, ino: fd + 1, mode: S_IFCHR | 0o666, nlink: 1, uid: 1000, gid: 1000,
          rdev: 0, size: fd === 0 ? io.stdin.length : 0, blksize: 4096, blocks: 0,
          atimeMs: t, mtimeMs: t, ctimeMs: t,
          isFile: () => false, isDirectory: () => false, isSymbolicLink: () => false };
      }
      const o = getFd(fd);
      if (o.kind === 'file') {
        const e = mem.get(o.path);
        if (!e) fail('EBADF');
        return mem.statObj(e);
      }
      const t = Date.now();
      const size = o.kind === 'stdin' ? io.stdin.length : 0;
      return { dev: 1, ino: 2, mode: S_IFCHR | 0o666, nlink: 1, uid: 1000, gid: 1000,
        rdev: 0, size, blksize: 4096, blocks: 0, atimeMs: t, mtimeMs: t, ctimeMs: t,
        isFile: () => false, isDirectory: () => false, isSymbolicLink: () => false };
    },
    stat(p) { const e = mem.get(p); if (!e) fail('ENOENT'); return mem.statObj(e); },
    lstat(p) { const e = mem.get(p, false); if (!e) fail('ENOENT'); return mem.statObj(e); },
    access(p, mode) {
      const e = mem.get(p);
      if (!e) fail('ENOENT');
      const m = e.mode & 0o777;
      if ((mode & 1) && !(m & 0o111)) fail('EACCES');
      if ((mode & 2) && !(m & 0o222)) fail('EACCES');
      if ((mode & 4) && !(m & 0o444)) fail('EACCES');
    },
    unlink(p) {
      p = mem.resolve(p); const e = mem.files.get(p);
      if (!e) fail('ENOENT'); if (e.type === 'dir') fail('EISDIR');
      mem.files.delete(p);
    },
    rename(a, b) {
      a = mem.resolve(a); b = mem.resolve(b);
      const e = mem.files.get(a); if (!e) fail('ENOENT');
      const be = mem.files.get(b);
      if (be && be.type === 'dir' && e.type !== 'dir') fail('EISDIR');
      mem.parentOk(b); mem.files.delete(a); mem.files.set(b, e);
    },
    mkdir(p, mode) {
      p = mem.resolve(p);
      if (mem.files.has(p)) fail('EEXIST');
      mem.parentOk(p);
      mem.add(p, { type: 'dir', mode: S_IFDIR | ((mode || 0o755) & 0o7777), data: new Uint8Array(0), ino: mem.ino++ });
      return 0;
    },
    rmdir(p) {
      p = mem.resolve(p); const e = mem.files.get(p);
      if (!e) fail('ENOENT'); if (e.type !== 'dir') fail('ENOTDIR');
      if (mem.readdir(p).length) fail('ENOTEMPTY');
      mem.files.delete(p); return 0;
    },
    chmod(p, mode) {
      const e = mem.get(p); if (!e) fail('ENOENT');
      e.mode = (e.mode & ~0o7777) | (mode & 0o7777); return 0;
    },
    fsync() { return 0; },
    fdatasync() { return 0; },
    ftruncate(fd, n) {
      const o = getFd(fd); if (o.kind !== 'file') fail('EINVAL');
      const e = mem.get(o.path); if (!e) fail('EBADF');
      const nd = new Uint8Array(Number(n)); nd.set(e.data.subarray(0, Math.min(e.data.length, nd.length))); e.data = nd; return 0;
    },
    fchmod(fd, mode) {
      const o = getFd(fd); if (o.kind !== 'file') return 0;
      const e = mem.get(o.path); if (!e) fail('EBADF');
      e.mode = (e.mode & ~0o7777) | (mode & 0o7777); return 0;
    },
    fchown() { return 0; },
    utimes(p, at, mt) {
      const e = mem.get(p); if (!e) fail('ENOENT');
      const conv = (v) => {
        if (v instanceof Date) return v.getTime();
        v = Number(v);
        return v < 1e12 ? v * 1000 : v;
      };
      e.atimeMs = conv(at); e.mtimeMs = conv(mt); e.ctimeMs = Date.now(); return 0;
    },
    realpath(p) {
      const rp = mem.resolve(p);
      if (!mem.files.has(rp)) fail('ENOENT');
      return rp;
    },
    readlink(p) {
      const e = mem.get(p, false); if (!e) fail('ENOENT');
      if (e.type !== 'symlink') fail('EINVAL');
      return e.target;
    },
    symlink(target, p) {
      p = mem.resolve(p);
      if (mem.files.has(p)) fail('EEXIST');
      mem.parentOk(p);
      mem.add(p, { type: 'symlink', mode: S_IFLNK | 0o777, data: new Uint8Array(0),
        target: String(target), ino: mem.ino++ });
      return 0;
    },
    link(a, b) {
      a = mem.resolve(a); b = mem.resolve(b);
      const e = mem.files.get(a); if (!e) fail('ENOENT');
      if (e.type === 'dir') fail('EPERM');
      if (mem.files.has(b)) fail('EEXIST');
      mem.parentOk(b); mem.files.set(b, e); return 0;
    },
    readdir(p) { return mem.readdir(p); },
    readFile(p) { const e = mem.get(p); if (!e) fail('ENOENT'); if (e.type === 'dir') fail('EISDIR'); return Uint8Array.from(e.data); },
    readHead(p, n) { const e = mem.get(p); if (!e) fail('ENOENT'); if (e.type !== 'file') fail('EISDIR'); return Uint8Array.from(e.data.subarray(0, n)); },
    randomBytes(n) { return new Uint8Array(crypto.randomBytes(n)); },
    umask() { return 0o022; },
    writeStderr(bytes) {
      for (let i = 0; i < bytes.length; i++) io.stderr.push(bytes[i]);
      return bytes.length;
    },
    now() { return Date.now(); },
    hrtimeNs() { return process.hrtime.bigint(); },
    yield() { return new Promise((resolve) => setImmediate(resolve)); },
    sleep(ms) { return new Promise((resolve) => setTimeout(resolve, Math.max(0, ms))); },
    sleepSync(ms) {
      try {
        const sab = new SharedArrayBuffer(4);
        Atomics.wait(new Int32Array(sab), 0, 0, Math.max(0, ms));
      } catch (e) {}
    },
    getuid() { return 1000; },
    geteuid() { return 1000; },
    getgid() { return 1000; },
    userInfo() { return { uid: 1000, gid: 1000, username: 'user', homedir: '/work', shell: '/bin/sh' }; },
    memoryUsageRss() { return process.memoryUsage().rss; },
    isatty(fd) { return extra.tty ? (fd === 0 || fd === 1 || fd === 2) : false; },
    ttySize(fd) {
      return extra.tty ? { rows: extra.rows || 24, cols: extra.cols || 80 } : null;
    },
    writeTerminal(fd, bytes) {
      for (let i = 0; i < bytes.length; i++) io.ttyOut.push(bytes[i]);
      return bytes.length;
    },
    watchSignal() { return false; },
    unwatchSignal() {},
    killSelf() {},
    installSigint() {},
    exit(code) { io.hostExit = code; },
    strerror(code) {
      try { return util.getSystemErrorMessage(-Math.abs(Number(code))) || ('Unknown error ' + code); }
      catch (e) { return 'Unknown error ' + code; }
    },
    spawn(cmd, opts) {
      return { status: 127, signal: null, signalNumber: 0, stdout: new Uint8Array(0), stderr: new Uint8Array(0) };
    },
    runSystem() { return { status: 127, signal: null, signalNumber: 0, signals: [] }; },
    findProgram(name) {
      name = path.basename(String(name || ''));
      if (name === 'sqlite3') return { name: 'sqlite3', moduleBytes: sqliteBytes };
      if (name === 'tcc') return { name: 'tcc', moduleBytes: tccBytes };
      if (APPLETS.has(name)) return { name: 'busybox', moduleBytes: extra.rootBytes || busyboxBytes };
      return null;
    },
    materializeElf() { return null; }
  };
  host.__fds = fds;
  host.__alloc = alloc;
  return host;
}

async function runProgram(mem, rootBytes, rootName, argv, env, stdin, extra) {
  extra = extra || {};
  const io = {
    stdin: Uint8Array.from(stdin || []), stdinPos: 0, stdout: [], stderr: [],
    ttyOut: [], hostExit: null
  };
  const host = makeHost(mem, null, io, extra);
  // std descriptors as the core expects to find them in its own table?  The
  // core installs 0/1/2 itself; the host only sees nodeFd 1/2 through write.
  const context = vm.createContext({
    WebAssembly, TextEncoder, TextDecoder, console: undefined,
    Uint8Array, Int32Array, DataView, ArrayBuffer, BigInt, Map, Set, Promise, JSON,
    Math, Date, Number, String, Object, Array, Error, TypeError, RangeError,
    Symbol, Boolean, RegExp, parseInt, parseFloat, isNaN, isFinite,
    Infinity, NaN, undefined,
    __host: host,
    __options: {
      rootBytes, rootName, argv, env,
      cwd: '/work', interactive: false, virtualTime: !!extra.virtualTime,
      pid: 1000 + (mem.pidSeq = (mem.pidSeq || 0) + 1), ppid: 1, umask: 0o022
    }
  });
  const strip = (s) => s.replace(/^#!.*\n/, '');
  vm.runInContext('try { delete globalThis.SharedArrayBuffer; } catch (e) {} try { delete globalThis.Atomics; } catch (e) {}', context);
  const nodeGlobals = vm.runInContext(
    "['require','process','Buffer','fs','os','child_process','setTimeout','module','exports','__dirname','__filename']" +
    ".filter(function (n) { return typeof globalThis[n] !== 'undefined'; }).join(',')", context);
  vm.runInContext('(function(){\n' + strip(wasmprocSrc) + '\n})()', context, { filename: 'wasmproc.js' });
  vm.runInContext('(function(){\n' + strip(wasmtermSrc) + '\n})()', context, { filename: 'wasmterm.js' });
  vm.runInContext('(function(){\n' + strip(wasmcoreSrc) + '\n})()', context, { filename: 'wasmcore.js' });
  let code;
  try {
    const core = vm.runInContext('globalThis.WasmGenCore.create(__host, __options)', context);
    if (extra.feeds) {
      for (const f of extra.feeds) {
        const bytes = typeof f.bytes === 'string'
          ? Array.from(Buffer.from(f.bytes, 'latin1')) : Array.from(f.bytes);
        setTimeout(() => {
          try { core.feedTerminal(Uint8Array.from(bytes)); } catch (e) {}
        }, f.afterMs || 0);
      }
    }
    let timer = null, timedOut = false;
    if (extra.timeoutMs) {
      timer = setTimeout(() => {
        timedOut = true;
        try { core.endTerminal(); } catch (e) {}
      }, extra.timeoutMs);
    }
    code = await core.run();
    if (timer) clearTimeout(timer);
    if (timedOut && extra.timeoutFails) code = 'timeout';
  } catch (e) {
    return { code: 1, stdout: Buffer.from(io.stdout), stderr: Buffer.from(io.stderr),
      ttyOut: Buffer.from(io.ttyOut), error: e };
  }
  if (io.hostExit !== null && (code === undefined || code === null)) code = io.hostExit;
  return { code, stdout: Buffer.from(io.stdout), stderr: Buffer.from(io.stderr),
    ttyOut: Buffer.from(io.ttyOut), nodeGlobals };
}

(async () => {
  const mem = new MemoryFs();
  const env = { PATH: '/bin', HOME: '/work', PWD: '/work', LANG: 'C' };
  let good = 0, total = 0;
  function check(name, cond, detail) {
    total++;
    if (cond) { good++; console.log('PASS ' + name); }
    else { console.log('FAIL ' + name + (detail ? ' — ' + detail : '')); }
  }
  async function shell(cmd, opts) {
    opts = opts || {};
    return runProgram(mem, busyboxBytes, 'busybox.wasm', ['busybox.wasm', 'sh', '-c', cmd],
      opts.env || env, opts.stdin, opts);
  }



  // scenarios 1-4 from mysh.py
  let r = await shell('echo a | cat');
  check('vm context has no node globals', r.nodeGlobals === '', r.nodeGlobals);
  check('scenario 1: echo a | cat', r.code === 0 && r.stdout.toString() === 'a\n',
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
  r = await shell('x=$(echo hi); echo $x');
  check('scenario 2: $(echo hi)', r.code === 0 && r.stdout.toString() === 'hi\n',
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
  r = await shell('echo "$(echo "$(echo "$(echo deep)")")"');
  check('scenario 3: nested $()', r.code === 0 && r.stdout.toString() === 'deep\n',
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
  r = await shell('x=$(exit 7); echo $?');
  check('scenario 4: status of $()', r.code === 0 && r.stdout.toString() === '7\n',
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);

  // sqlite3 with a database file in the in-memory filesystem, across two runs
  r = await shell(`echo 'create table t(a,b); insert into t values(1,"x"),(2,"y");' | sqlite3 /work/db`);
  check('sqlite3 create db in memory', r.code === 0,
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
  r = await shell(`echo 'select a,b from t order by a desc;' | sqlite3 /work/db`);
  check('sqlite3 select from db file', r.code === 0 && r.stdout.toString() === '2|y\n1|x\n',
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell(`echo 'select count(*), sum(a) from t;' | sqlite3 /work/db`);
  const dbEntry = mem.get('/work/db');
  check('sqlite3 db file has both rows', r.code === 0 && r.stdout.toString() === '2|3\n' && dbEntry && dbEntry.data.length > 0,
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} db=${dbEntry ? dbEntry.data.length : 'none'}`);

  // virtual time: two seconds of sleep are instant and the clock advances by 2
  r = await shell('date +%s; sleep 2; date +%s', { virtualTime: true });
  check('virtual time clock follows sleep', r.code === 0 && r.stdout.toString() === '1700000000\n1700000002\n',
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);

  // real time is the default: sleep really waits (setTimeout) and the clock follows
  const t0 = Date.now();
  r = await shell('date +%s; sleep 1; date +%s');
  const wall = Date.now() - t0;
  const ts = r.stdout.toString().trim().split('\n').map(Number);
  check('real time clock follows sleep by default',
    r.code === 0 && ts.length === 2 && ts[1] - ts[0] >= 1 && ts[1] - ts[0] <= 2 && wall >= 900,
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} wall=${wall} err=${JSON.stringify(r.stderr.toString())}`);

  // The scheduler must return to the host event loop regularly while a
  // pure wasm pipeline or sort is running: a host timer has to tick and the
  // longest gap between ticks stays well below the 100 ms guard.
  async function withTickTimer(fn, intervalMs) {
    let last = Date.now(), ticks = 0, maxGap = 0;
    const iv = setInterval(() => {
      const now = Date.now();
      maxGap = Math.max(maxGap, now - last);
      last = now;
      ticks++;
    }, intervalMs);
    try { return { r: await fn(), ticks, maxGap }; }
    finally { clearInterval(iv); }
  }
  const tYes = await withTickTimer(() => shell('yes | cat | head -c 2000000 > /dev/null'), 5);
  check('host timer ticks during yes | cat (2 MB through a pipe)',
    tYes.r.code === 0 && tYes.ticks >= 10 && tYes.maxGap < 100,
    `rc=${tYes.r.code} ticks=${tYes.ticks} maxGap=${tYes.maxGap}ms err=${JSON.stringify(tYes.r.stderr.toString())}`);
  const tSort = await withTickTimer(() => shell('seq 200000 | sort -rn > /dev/null'), 5);
  // sort's comparison phase is pure wasm compute without a host call, so the
  // host timer cannot tick inside it unless the module was built with
  // --yield-loops; the gap is recorded and compared in the report.
  check('seq 200000 | sort -rn completes; host timer gap recorded',
    tSort.r.code === 0,
    `rc=${tSort.r.code} ticks=${tSort.ticks} maxGap=${tSort.maxGap}ms err=${JSON.stringify(tSort.r.stderr.toString())}`);
  console.log(`MEASURE vm host timer max gap: yes|cat=${tYes.maxGap}ms (ticks=${tYes.ticks}), ` +
    `seq|sort=${tSort.maxGap}ms (ticks=${tSort.ticks})`);

  // --yield-loops: a pure wasm counting loop must return to the scheduler
  // and to the host event loop, so another process (and a signal) can run.
  if (process.argv.includes('--busybox-yield')) {
    r = await runProgram(mem, busyboxYieldBytes, 'busybox.wasm',
      ['busybox.wasm', 'sh', '-c',
        '(while :; do :; done) & p=$!; sleep 0.5; kill $p; wait $p; echo rc=$?'], env);
    check('--yield-loops: counting child does not starve the shell',
      r.code === 0 && r.stdout.toString() === 'rc=143\n',
      `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
    r = await runProgram(mem, busyboxYieldBytes, 'busybox.wasm',
      ['busybox.wasm', 'sh', '-c',
        '(while :; do :; done) & p=$!; sleep 0.2; timeout 0.3 sleep 5; echo rc=$?; kill $p; wait $p'], env);
    check('--yield-loops: sleep/timeout runs beside a counting child',
      r.code === 143 && r.stdout.toString() === 'rc=143\n',
      `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
    r = await runProgram(mem, busyboxYieldBytes, 'busybox.wasm',
      ['busybox.wasm', 'sh', '-c',
        '(while :; do :; done) & a=$!; (while :; do :; done) & b=$!; ' +
        'i=0; while [ $i -lt 3 ]; do echo tick; i=$((i+1)); sleep 0.2; done; ' +
        'kill $a $b; wait $a $b 2>/dev/null'], env);
    check('--yield-loops: two counters and a ticking third process',
      r.code === 143 && r.stdout.toString() === 'tick\ntick\ntick\n',
      `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())}`);
  }

  // tcc -c inside the in-memory filesystem, compared with native py-tcc
  const hello = 'int f(int a, int b){return a*b+3;}\n';
  mem.put('/work/hello.c', Buffer.from(hello), 0o644);
  r = await shell('tcc -c hello.c -o hello.o');
  const obj = mem.get('/work/hello.o');
  let refBytes = null;
  if (pytcc) {
    const td = fs.mkdtempSync(path.join(os.tmpdir(), 'vmref-'));
    try {
      fs.writeFileSync(path.join(td, 'hello.c'), hello);
      const pr = child_process.spawnSync(path.resolve(pytcc), ['-c', 'hello.c', '-o', 'hello.o'], { cwd: td });
      if (pr.status === 0) refBytes = fs.readFileSync(path.join(td, 'hello.o'));
    } finally { fs.rmSync(td, { recursive: true, force: true }); }
  }
  const same = !!(obj && refBytes && Buffer.compare(Buffer.from(obj.data), refBytes) === 0);
  check('tcc -c hello.c in vm equals py-tcc', r.code === 0 && same,
    `rc=${r.code} out=${JSON.stringify(r.stdout.toString())} err=${JSON.stringify(r.stderr.toString())} ` +
    `obj=${obj ? obj.data.length : 'none'} ref=${refBytes ? refBytes.length : 'none'}`);

  // ---------------- terminal (tty) scenarios in the vm ----------------
  // The host only feeds bytes and collects output; line discipline, termios,
  // echo, signals and canonical/raw modes all live in tools/wasmterm.js.
  const ttyEnv = Object.assign({}, env, { PS1: '# ', TERM: 'dumb' });
  function ttyOutOf(r) { return r.ttyOut.toString('latin1'); }

  mem.put('/work/hello.txt', Buffer.from('contents of hello\n'), 0o644);
  mem.put('/work/tabfile.txt', Buffer.from('tab completion worked\n'), 0o644);
  let longText = '';
  for (let i = 1; i <= 100; i++) longText += 'line ' + i + '\n';
  mem.put('/work/long.txt', Buffer.from(longText), 0o644);
  mem.put('/work/v.txt', Buffer.from('line one\n'), 0o644);

  r = await runProgram(mem, busyboxBytes, 'busybox.wasm', ['busybox.wasm', 'sh', '-i'],
    ttyEnv, null, {
      tty: true, rows: 24, cols: 80, timeoutMs: 5000, timeoutFails: true,
      feeds: [
        { afterMs: 100, bytes: 'echo hello\n' },
        { afterMs: 250, bytes: 'echo abX\x7f\n' },
        { afterMs: 400, bytes: 'echo one\n' },
        { afterMs: 550, bytes: 'echo two\n' },
        { afterMs: 700, bytes: '\x1b[A\n' },
        { afterMs: 850, bytes: 'cat tabf\t\n' },
        { afterMs: 1000, bytes: 'exit\n' }
      ]
    });
  let tout = ttyOutOf(r);
  const twoCount = (tout.match(/two\r\n/g) || []).length;
  check('tty: prompt, echo, backspace, history, tab completion',
    r.code === 0 && tout.includes('# ') && tout.includes('hello\r\n') &&
    tout.includes('ab\r\n') && !tout.includes('abX\r\n') && twoCount >= 2 &&
    tout.includes('tab completion worked\r\n'),
    `rc=${r.code} two=${twoCount} out=${JSON.stringify(tout)} err=${JSON.stringify(r.stderr.toString())}`);

  r = await runProgram(mem, busyboxBytes, 'busybox.wasm', ['busybox.wasm', 'sh', '-i'],
    ttyEnv, null, {
      tty: true, timeoutMs: 3000, timeoutFails: true,
      feeds: [
        { afterMs: 100, bytes: '\x03' },
        { afterMs: 250, bytes: 'echo alive\n' },
        { afterMs: 400, bytes: 'exit\n' }
      ]
    });
  tout = ttyOutOf(r);
  check('tty: Ctrl-C at prompt keeps the shell',
    r.code === 0 && tout.includes('alive\r\n') && tout.includes('^C'),
    `rc=${r.code} out=${JSON.stringify(tout)}`);

  r = await runProgram(mem, busyboxBytes, 'busybox.wasm', ['busybox.wasm', 'sh', '-i'],
    ttyEnv, null, {
      tty: true, timeoutMs: 3000, timeoutFails: true,
      feeds: [
        { afterMs: 100, bytes: 'cat\n' },
        { afterMs: 250, bytes: 'abc\n' },
        { afterMs: 400, bytes: '\x03' },
        { afterMs: 550, bytes: 'echo back\n' },
        { afterMs: 700, bytes: 'exit\n' }
      ]
    });
  tout = ttyOutOf(r);
  check('tty: Ctrl-C interrupts foreground cat, shell survives',
    r.code === 0 && tout.includes('abc\r\n') && tout.includes('back\r\n'),
    `rc=${r.code} out=${JSON.stringify(tout)} err=${JSON.stringify(r.stderr.toString())}`);

  r = await runProgram(mem, busyboxBytes, 'busybox.wasm', ['busybox.wasm', 'sh', '-i'],
    ttyEnv, null, {
      tty: true, timeoutMs: 3000, timeoutFails: true,
      feeds: [{ afterMs: 100, bytes: '\x04' }]
    });
  check('tty: Ctrl-D at prompt exits the shell', r.code === 0,
    `rc=${r.code} out=${JSON.stringify(ttyOutOf(r))} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell('stty size', { tty: true, rows: 24, cols: 80, timeoutMs: 3000, timeoutFails: true });
  check('tty: stty size reports the window size',
    r.code === 0 && ttyOutOf(r).includes('24 80\r\n'),
    `rc=${r.code} out=${JSON.stringify(ttyOutOf(r))} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell('stty -a', { tty: true, rows: 30, cols: 100, timeoutMs: 3000, timeoutFails: true });
  tout = ttyOutOf(r);
  check('tty: stty -a reports window size and flags',
    r.code === 0 && tout.includes('rows 30') && tout.includes('columns 100') &&
    tout.includes('icanon') && tout.includes('echo'),
    `rc=${r.code} out=${JSON.stringify(tout)} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell('less /work/long.txt', {
    tty: true, rows: 24, cols: 80, timeoutMs: 3000, timeoutFails: true,
    feeds: [{ afterMs: 250, bytes: 'q' }]
  });
  tout = ttyOutOf(r);
  check('tty: less displays a file and quits on q',
    r.code === 0 && tout.includes('line 1') && !tout.includes('line 100'),
    `rc=${r.code} out=${JSON.stringify(tout.slice(0, 600))} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell('vi /work/v.txt', {
    tty: true, rows: 24, cols: 80, timeoutMs: 4000, timeoutFails: true,
    feeds: [
      { afterMs: 250, bytes: 'ihello ' },
      { afterMs: 400, bytes: '\x1b' },
      { afterMs: 600, bytes: ':wq\n' }
    ]
  });
  const v = mem.get('/work/v.txt');
  const vtext = v ? Buffer.from(v.data).toString('latin1') : '';
  check('tty: vi insert, escape, :wq writes the file',
    r.code === 0 && vtext.includes('line one') && vtext.includes('hello '),
    `rc=${r.code} file=${JSON.stringify(vtext)} out=${JSON.stringify(ttyOutOf(r))} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell("sh -c 'sleep 5; echo no'", {
    tty: true, timeoutMs: 3000, timeoutFails: true,
    feeds: [{ afterMs: 250, bytes: '\x03' }]
  });
  tout = ttyOutOf(r);
  check('tty: Ctrl-C kills a non-interactive sh -c before its next command',
    r.code !== 0 && !tout.includes('no\r\n'),
    `rc=${r.code} out=${JSON.stringify(tout)} err=${JSON.stringify(r.stderr.toString())}`);

  r = await shell("sh -c \"trap 'echo caught' INT; sleep 5; echo after\"", {
    tty: true, timeoutMs: 3000, timeoutFails: true,
    feeds: [{ afterMs: 250, bytes: '\x03' }]
  });
  tout = ttyOutOf(r);
  check('tty: trap INT runs in the shell and the script continues',
    r.code === 0 && tout.includes('caught\r\n') && tout.includes('after\r\n'),
    `rc=${r.code} out=${JSON.stringify(tout)} err=${JSON.stringify(r.stderr.toString())}`);

  r = await runProgram(mem, busyboxBytes, 'busybox.wasm', ['busybox.wasm', 'sh', '-i'],
    ttyEnv, null, {
      tty: true, timeoutMs: 5000, timeoutFails: true,
      feeds: [
        { afterMs: 100, bytes: 'sleep 1 &\n' },
        { afterMs: 250, bytes: 'cat\n' },
        { afterMs: 400, bytes: '\x03' },
        { afterMs: 550, bytes: 'wait; echo status=$?\n' },
        { afterMs: 1800, bytes: 'echo alive\n' },
        { afterMs: 1950, bytes: 'exit\n' }
      ]
    });
  tout = ttyOutOf(r);
  check('tty: Ctrl-C does not touch a background job',
    r.code === 0 && tout.includes('status=0') && tout.includes('alive\r\n'),
    `rc=${r.code} out=${JSON.stringify(tout)} err=${JSON.stringify(r.stderr.toString())}`);

  console.log(`wasm core in vm: ${good}/${total}`);
  process.exit(good === total ? 0 : 1);
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
