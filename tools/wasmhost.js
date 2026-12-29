#!/usr/bin/env node
// A small JavaScript host for wasm modules materialized by wasmmat.py.
//
// The program wasm module contains its own C library (memory, strings, malloc,
// printf, stdio).  Only OS-level calls cross this boundary: file descriptors,
// the process (exit, pid, environment), time, signals and program lookup.
// The wasm-side core is tools/wasmcore.js (pure JavaScript, no node globals);
// this file is the thin node layer.  See docs/WASMGEN.md for the host API.
//
// Usage: node tools/wasmhost.js program.wasm [program arguments...]

'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const util = require('util');
const crypto = require('crypto');
const tty = require('tty');
const child_process = require('child_process');

require(path.join(__dirname, 'wasmproc.js'));
require(path.join(__dirname, 'wasmterm.js'));
require(path.join(__dirname, 'wasmcore.js'));

const BUSYBOX_APPLETS = ["[", "[[", "ash", "awk", "base32", "base64", "basename", "bc", "bunzip2", "bzcat", "cat", "chmod", "cksum", "cmp", "comm", "cp", "crc32", "cut", "date", "dc", "dd", "diff", "dirname", "du", "echo", "ed", "egrep", "env", "expand", "expr", "factor", "false", "fgrep", "find", "fold", "grep", "groups", "gunzip", "gzip", "head", "hexdump", "id", "install", "kill", "link", "ln", "ls", "md5sum", "mkdir", "mktemp", "mv", "nl", "nohup", "nproc", "od", "paste", "patch", "pipe_progress", "printenv", "printf", "pwd", "readlink", "realpath", "rev", "rm", "rmdir", "run-parts", "sed", "seq", "sh", "sha1sum", "sha256sum", "sha512sum", "shuf", "sleep", "sort", "split", "stat", "strings", "sum", "sync", "tac", "tail", "tar", "tee", "test", "timeout", "touch", "tr", "tree", "true", "truncate", "tsort", "tty", "uname", "unexpand", "uniq", "unlink", "unzip", "usleep", "uudecode", "uuencode", "wc", "which", "whoami", "xargs", "xxd", "yes", "zcat"];

const SIGNAL_BY_NUM = new Map();
for (const [name, num] of Object.entries(os.constants.signals)) {
  if (!SIGNAL_BY_NUM.has(num)) SIGNAL_BY_NUM.set(num, name);
}
function signalNumber(name) {
  if (!name) return 0;
  return os.constants.signals[name] || 0;
}
function withZeroUmask(fn) {
  let old = 0, changed = false;
  try { old = process.umask(0); changed = true; } catch (e) {}
  try { return fn(); } finally {
    if (changed) { try { process.umask(old); } catch (e) {} }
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
  const rootDir = path.dirname(path.resolve(wasmPath));
  const progDirs = [];
  if (process.env.WASMGEN_PROGDIR) progDirs.push(path.resolve(process.env.WASMGEN_PROGDIR));
  progDirs.push(rootDir);

  const elfCache = new Map();
  let elfCounter = 0;

  function findBusybox() {
    const cands = [];
    if (process.env.WASMGEN_BUSYBOX) cands.push(process.env.WASMGEN_BUSYBOX);
    for (const d of progDirs) cands.push(path.join(d, 'busybox.wasm'));
    for (const c of cands) {
      try { if (c && fs.existsSync(c) && fs.statSync(c).isFile()) return c; } catch (e) {}
    }
    return null;
  }
  function findProgram(name) {
    if (!name) return null;
    name = path.basename(String(name));
    // explicit own program module <name>.wasm wins over the busybox applet
    for (const d of progDirs) {
      const c = path.join(d, name + '.wasm');
      try {
        if (fs.existsSync(c) && fs.statSync(c).isFile())
          return { modulePath: c, applet: null, name: c };
      } catch (e) {}
    }
    const bb = findBusybox();
    if (bb && (BUSYBOX_APPLETS.indexOf(name) >= 0 || name === 'busybox'))
      return { modulePath: bb, applet: name === 'busybox' ? null : name, name: bb };
    return null;
  }
  function materializeElf(abs, cwd) {
    const mat = process.env.WASMGEN_WASMMAT;
    if (!mat) return null;
    try {
      const st = fs.statSync(abs);
      if (!st.isFile()) return null;
      cwd = path.resolve(cwd || process.cwd());
      abs = path.resolve(abs);
      if (abs !== cwd && !abs.startsWith(cwd + path.sep)) return null;
      const head = Buffer.alloc(4);
      const fd = fs.openSync(abs, 'r');
      let n = 0;
      try { n = fs.readSync(fd, head, 0, 4, 0); } finally { fs.closeSync(fd); }
      if (n < 4 || head.toString('latin1') !== '\x7fELF') return null;
      const key = abs + ':' + st.mtimeMs + ':' + st.size;
      if (elfCache.has(key)) return elfCache.get(key);
      const out = path.join(os.tmpdir(), 'wasmgen-elf-' + process.pid + '-' + (++elfCounter) + '.wasm');
      const py = process.env.WASMGEN_PYTHON || 'python3';
      const r = child_process.spawnSync(py, [mat, abs, '-o', out, '--copy-stack'],
        { stdout: 'pipe', stderr: 'pipe', timeout: 180000 });
      if (r.status !== 0) {
        try { process.stderr.write(r.stderr || ''); } catch (e) {}
        elfCache.set(key, null);
        return null;
      }
      const bytes = fs.readFileSync(out);
      try { fs.unlinkSync(out); } catch (e) {}
      elfCache.set(key, bytes);
      return bytes;
    } catch (e) {
      return null;
    }
  }

  function runSystem(cmd, pid, active) {
    if (!active) {
      const r = child_process.spawnSync(cmd, { shell: true, stdio: 'inherit' });
      return { status: r.status, signal: r.signal, signalNumber: signalNumber(r.signal), signals: [] };
    }
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'wasmsig-'));
    const logPath = path.join(dir, 'kills');
    fs.writeFileSync(logPath, '');
    const shim =
      "kill() { last=''; for a in \"$@\"; do last=\"$a\"; done; " +
      "if [ \"$last\" = \"$WASMGEN_PID\" ]; then printf '%s\\n' \"$*\" >> \"$WASMGEN_KILL_LOG\"; " +
      "else command kill \"$@\"; fi; }\n";
    const r = child_process.spawnSync(shim + cmd, {
      shell: true, stdio: 'inherit',
      env: { ...process.env, WASMGEN_PID: String(pid), WASMGEN_KILL_LOG: logPath }
    });
    let lines = [];
    try { lines = fs.readFileSync(logPath, 'utf8').split('\n').filter((x) => x.trim()); } catch (e) {}
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) {}
    const signals = [];
    for (const line of lines) {
      const parts = line.trim().split(/\s+/);
      const last = parts[parts.length - 1];
      if (Number(last) !== Number(pid) && Number(last) !== 0) continue;
      let tok = parts[0];
      if (tok.startsWith('-')) tok = tok.slice(1);
      const s = /^\d+$/.test(tok) ? Number(tok)
        : (os.constants.signals[tok.startsWith('SIG') ? tok : 'SIG' + tok] || 0);
      if (s > 0) signals.push(s);
    }
    return { status: r.status, signal: r.signal, signalNumber: signalNumber(r.signal), signals };
  }

  function spawnHost(cmd, opts) {
    opts = opts || {};
    const mode = opts.mode || null;
    const stdio = opts.stdio || (mode === 'read' ? ['inherit', 'pipe', 'inherit']
      : (mode === 'write' ? ['pipe', 'inherit', 'inherit'] : 'inherit'));
    const r = child_process.spawnSync(cmd, {
      shell: opts.shell !== false, input: opts.input, encoding: null,
      stdio, maxBuffer: opts.maxBuffer || 1024 * 1024 * 256
    });
    return {
      status: r.status,
      signal: r.signal,
      signalNumber: signalNumber(r.signal),
      stdout: r.stdout ? new Uint8Array(r.stdout.buffer, r.stdout.byteOffset, r.stdout.byteLength) : undefined,
      stderr: r.stderr ? new Uint8Array(r.stderr.buffer, r.stderr.byteOffset, r.stderr.byteLength) : undefined
    };
  }

  // Console input (fd 0 when it is not a terminal): bytes are collected by a
  // stream listener, and a read with nothing buffered returns a Promise.  The
  // wasm core suspends the process on a Promise (just like reading an empty
  // wasm pipe), lets other processes run and the event loop deliver input,
  // and never hands the program EAGAIN from a nonblocking node stdin.
  let stdinState = null;
  function stdinInit() {
    if (stdinState) return stdinState;
    const q = { chunks: [], head: 0, eof: false, waiters: [] };
    const notify = () => {
      const ws = q.waiters;
      q.waiters = [];
      for (const w of ws) w();
    };
    process.stdin.on('data', (chunk) => {
      if (chunk && chunk.length) q.chunks.push(Buffer.from(chunk));
      notify();
    });
    process.stdin.on('end', () => { q.eof = true; notify(); });
    process.stdin.on('error', () => { q.eof = true; notify(); });
    process.stdin.resume();
    stdinState = q;
    return q;
  }
  function stdinTake(q, buf, off, len) {
    let total = 0;
    while (total < len && q.head < q.chunks.length) {
      const c = q.chunks[q.head];
      const n = Math.min(len - total, c.length);
      buf.set(c.subarray(0, n), off + total);
      total += n;
      if (n === c.length) q.head++;
      else q.chunks[q.head] = c.subarray(n);
    }
    if (q.head >= q.chunks.length) { q.chunks = []; q.head = 0; }
    return total;
  }
  function stdinRead(buf, off, len) {
    const q = stdinInit();
    if (q.head < q.chunks.length) return stdinTake(q, buf, off, len);
    if (q.eof) return 0;
    let waiter = null;
    const promise = new Promise((resolve) => {
      waiter = () => {
        const at = q.waiters.indexOf(waiter);
        if (at >= 0) q.waiters.splice(at, 1);
        if (q.head < q.chunks.length) resolve(stdinTake(q, buf, off, len));
        else if (q.eof) resolve(0);
        else q.waiters.push(waiter);
      };
      q.waiters.push(waiter);
    });
    promise.cancel = () => {
      const at = q.waiters.indexOf(waiter);
      if (at >= 0) q.waiters.splice(at, 1);
    };
    return promise;
  }

  const host = {
    // files and descriptors
    open: (p, flags, mode) => withZeroUmask(() => fs.openSync(p, flags, mode)),
    close: (fd) => { fs.closeSync(fd); return 0; },
    read: (fd, buf, off, len, pos, mayWait) => {
      const p = (pos === undefined || pos === null) ? null : pos;
      if (fd === 0 && p === null && mayWait && !tty.isatty(0))
        return stdinRead(buf, off, len);
      return fs.readSync(fd, buf, off, len, p);
    },
    write: (fd, buf, off, len, pos) => {
      const p = (pos === undefined || pos === null) ? null : pos;
      return fs.writeSync(fd, buf, off, len, p);
    },
    fstat: (fd) => fs.fstatSync(fd),
    stat: (p) => fs.statSync(p),
    lstat: (p) => fs.lstatSync(p),
    access: (p, mode) => fs.accessSync(p, mode),
    unlink: (p) => fs.unlinkSync(p),
    rename: (a, b) => fs.renameSync(a, b),
    mkdir: (p, mode) => withZeroUmask(() => fs.mkdirSync(p, { mode })),
    rmdir: (p) => fs.rmdirSync(p),
    chmod: (p, mode) => fs.chmodSync(p, mode),
    fsync: (fd) => fs.fsyncSync(fd),
    fdatasync: (fd) => (typeof fs.fdatasyncSync === 'function' ? fs.fdatasyncSync(fd) : fs.fsyncSync(fd)),
    ftruncate: (fd, n) => fs.ftruncateSync(fd, n),
    fchmod: (fd, mode) => fs.fchmodSync(fd, mode),
    fchown: (fd, uid, gid) => fs.fchownSync(fd, uid, gid),
    utimes: (p, at, mt) => fs.utimesSync(p, at, mt),
    realpath: (p) => fs.realpathSync(p),
    readlink: (p) => fs.readlinkSync(p),
    symlink: (target, p) => {
      const t = (target instanceof Uint8Array) ? Buffer.from(target) : String(target);
      fs.symlinkSync(t, p);
    },
    link: (a, b) => fs.linkSync(a, b),
    readdir: (p) => fs.readdirSync(p, { withFileTypes: true }),
    readFile: (p) => fs.readFileSync(p),
    readHead: (p, n) => {
      const fd = fs.openSync(p, 'r');
      try {
        const b = Buffer.alloc(n);
        const got = fs.readSync(fd, b, 0, n, 0);
        return new Uint8Array(b.buffer, b.byteOffset, got);
      } finally { fs.closeSync(fd); }
    },
    randomBytes: (n) => crypto.randomBytes(n),
    umask: () => process.umask(),

    // console
    writeStderr: (bytes) => {
      try { return fs.writeSync(2, bytes); } catch (e) { return -1; }
    },
    writeTerminal: (fd, bytes) => {
      try { return fs.writeSync(fd, bytes); } catch (e) { return -1; }
    },

    // time
    now: () => Date.now(),
    hrtimeNs: () => process.hrtime.bigint(),
    // Hand the event loop a turn between scheduler slices (browser host:
    // MessageChannel; setTimeout(0) is clamped to 4 ms there).
    yield: () => new Promise((resolve) => setImmediate(resolve)),
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms))),
    sleepSync: (ms) => {
      try {
        const sab = new SharedArrayBuffer(4);
        Atomics.wait(new Int32Array(sab), 0, 0, Math.max(0, ms));
      } catch (e) {}
    },

    // process, signals, tty
    getuid: () => (typeof process.getuid === 'function' ? process.getuid() : 1000),
    geteuid: () => (typeof process.geteuid === 'function' ? process.geteuid() : 1000),
    getgid: () => (typeof process.getgid === 'function' ? process.getgid() : 1000),
    userInfo: () => os.userInfo(),
    memoryUsageRss: () => process.memoryUsage().rss,
    isatty: (fd) => { try { return tty.isatty(fd); } catch (e) { return false; } },
    ttySize: (fd) => {
      try {
        if (!tty.isatty(fd)) return null;
        const rows = process.stdout.rows || 24;
        const cols = process.stdout.columns || 80;
        return { rows, cols };
      } catch (e) { return null; }
    },
    watchSignal: (num, cb) => {
      const name = SIGNAL_BY_NUM.get(num);
      if (!name) return false;
      process.on(name, cb);
      return true;
    },
    unwatchSignal: (num, cb) => {
      const name = SIGNAL_BY_NUM.get(num);
      if (name) process.removeListener(name, cb);
    },
    killSelf: (num) => {
      const name = SIGNAL_BY_NUM.get(num);
      if (name) {
        try {
          const h = () => {};
          process.on(name, h);
          process.removeListener(name, h);
        } catch (e) {}
        try { process.kill(process.pid, name); } catch (e) {}
      }
    },
    installSigint: (cb) => { process.on('SIGINT', cb); },
    exit: (code) => process.exit(code),

    // errors and system helpers
    strerror: (code) => {
      try { return util.getSystemErrorMessage(-Math.abs(Number(code))) || ('Unknown error ' + code); }
      catch (e) { return 'Unknown error ' + code; }
    },
    spawn: spawnHost,
    runSystem: runSystem,
    findProgram: findProgram,
    materializeElf: materializeElf
  };

  const options = {
    rootBytes,
    rootName: wasmPath,
    argv: [path.basename(wasmPath)].concat(progArgs),
    env: process.env,
    cwd: process.cwd(),
    interactive: tty.isatty(0) || process.env.WASMGEN_INTERACTIVE === '1',
    virtualTime: process.env.WASMGEN_VIRTUAL_TIME === '1',
    pid: process.pid,
    ppid: process.ppid || 1,
    umask: process.umask()
  };
  const core = globalThis.WasmGenCore.create(host, options);
  let ttyStarted = false;
  let savedTtyState = null;
  if (tty.isatty(0)) {
    // node/libuv's raw mode leaves the kernel's ONLCR output flag in place on
    // some platforms, which turns the discipline's CRLF into CRCRLF.  Save
    // the terminal state and disable ONLCR explicitly; restore on exit.
    try {
      savedTtyState = child_process.execFileSync('stty', ['-g'],
        { stdio: [process.stdin.fd, 'pipe', 'ignore'], encoding: 'utf8' }).trim();
    } catch (e) { savedTtyState = null; }
    try { process.stdin.setRawMode(true); } catch (e) {}
    try {
      child_process.execFileSync('stty', ['-onlcr'],
        { stdio: [process.stdin.fd, process.stdout.fd, process.stderr.fd] });
    } catch (e) {}
    process.stdin.resume();
    process.stdin.on('data', (buf) => {
      try {
        core.feedTerminal(new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength));
      } catch (e) {
        console.error(e && e.stack || e);
      }
    });
    process.stdin.on('end', () => { try { core.endTerminal(); } catch (e) {} });
    process.on('SIGWINCH', () => {
      try { core.resizeTerminal(process.stdout.columns, process.stdout.rows); } catch (e) {}
    });
    ttyStarted = true;
  }
  const cleanupTty = () => {
    if (!ttyStarted) return;
    try { process.stdin.setRawMode(false); } catch (e) {}
    try { process.stdin.pause(); } catch (e) {}
    if (savedTtyState) {
      try {
        child_process.execFileSync('stty', [savedTtyState],
          { stdio: [process.stdin.fd, process.stdout.fd, process.stderr.fd] });
      } catch (e) {}
    }
  };
  core.run().then(
    (code) => { cleanupTty(); process.exitCode = code; },
    (e) => { cleanupTty(); console.error(e && e.stack || e); process.exit(1); }
  );
}

main();
