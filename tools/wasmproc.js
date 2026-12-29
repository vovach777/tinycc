// A small cooperative process scheduler for wasm programs run by wasmhost.js.
//
// Pure JavaScript: no require(), no fs, no process.  The host gives it modules,
// file descriptors and an adapter for the OS; the scheduler gives the host a
// turn whenever a process has to be suspended (fork/exec/blocking I/O).
'use strict';

class ExitError extends Error {
  constructor(code) { super('exit ' + code); this.code = Number(code) & 0xff; }
}

class TerminateError extends Error {
  constructor(signal) { super('signal ' + signal); this.signal = Number(signal) & 0x7f; }
}

class Pipe {
  constructor(capacity = 65536) {
    this.capacity = capacity;
    this.chunks = [];
    this.len = 0;
    this.readers = 0;
    this.writers = 0;
  }
  addReader() { this.readers++; }
  addWriter() { this.writers++; }
  removeReader() { this.readers--; }
  removeWriter() { this.writers--; }
  read(max) {
    if (max <= 0) return new Uint8Array(0);
    if (this.len === 0) return null;
    const n = Math.min(max, this.len);
    const out = new Uint8Array(n);
    let off = 0;
    while (off < n) {
      const c = this.chunks[0];
      const take = Math.min(c.length, n - off);
      out.set(c.subarray(0, take), off);
      off += take;
      if (take === c.length) this.chunks.shift();
      else this.chunks[0] = c.subarray(take);
    }
    this.len -= n;
    return out;
  }
  write(bytes) {
    if (this.readers <= 0) return { n: 0, epipe: true, block: false };
    const space = this.capacity - this.len;
    if (space <= 0) return { n: 0, epipe: false, block: true };
    const n = Math.min(bytes.length, space);
    if (n > 0) {
      this.chunks.push(Uint8Array.from(bytes.subarray(0, n)));
      this.len += n;
    }
    return { n, epipe: false, block: n < bytes.length };
  }
}

class Process {
  constructor(scheduler, pid, ppid, moduleRec) {
    this.sched = scheduler;
    this.pid = pid;
    this.pgid = pid;
    this.ppid = ppid;
    this.moduleRec = moduleRec;
    this.status = 'ready';   // ready | running | blocked | forking | execing | exited
    this.fresh = true;
    this.resuming = false;
    this.pending = null;
    this.rt = null;          // the host's wasm/runtime state for this process
    this.argv = [];
    this.env = new Map();
    this.cwd = '/';
    this.entryArgs = [];
    this.parent = null;
    this.children = new Map();
    this.zombies = [];
    this.exitCode = 0;
    this.exitSignal = 0;
    this.waitStatus = 0;
  }
  suspend(kind) {
    this.status = kind;
    this.resuming = true;
    const rt = this.rt;
    if (rt && rt.exp && rt.exp.__cs_suspend) rt.exp.__cs_suspend.value = 1n;
  }
}

class Scheduler {
  constructor(host) {
    this.host = host;
    this.procs = new Map();
    this.root = null;
    this.current = null;
    this.nextPid = 100000;
    this.clockMs = 0;
    this.sliceMs = 10;   // yield to the host event loop at least this often
    this.lastPid = 0;    // round-robin cursor for pickRunnable()
  }
  allocatePid() {
    let p = this.nextPid++;
    while (this.procs.has(p)) p = this.nextPid++;
    return p;
  }
  addRoot(proc) {
    this.root = proc;
    this.procs.set(proc.pid, proc);
  }
  addChild(child) {
    this.procs.set(child.pid, child);
    const par = child.parent;
    if (par) par.children.set(child.pid, child);
  }
  finish(proc, code, signal) {
    if (proc.status === 'exited') return;
    proc.status = 'exited';
    proc.exitCode = Number(code) & 0xff;
    proc.exitSignal = Number(signal) & 0x7f;
    proc.waitStatus = proc.exitSignal ? (proc.exitSignal & 0x7f)
      : ((proc.exitCode & 0xff) << 8);
    try { this.host.closeAllFds(proc); } catch (e) {}
    const par = proc.parent;
    if (par && par.status !== 'exited') {
      if (!par.zombies.includes(proc)) par.zombies.push(proc);
      // POSIX: the parent gets SIGCHLD when a child terminates. The default
      // disposition is to ignore it, so only queue it if a handler is set.
      try { this.host.childExited(proc); } catch (e) {}
    }
  }
  hasWaitable(proc, pid) {
    if (pid > 0) {
      const c = proc.children.get(pid);
      return !!(c && c.status === 'exited');
    }
    for (const c of proc.zombies) if (c.status === 'exited') return true;
    return false;
  }
  hasAnyChild(proc) {
    return proc.children.size > 0;
  }
  takeWait(proc, pid) {
    let child = null;
    if (pid > 0) {
      const c = proc.children.get(pid);
      if (!c) return { err: true };
      if (c.status !== 'exited') return { done: false };
      child = c;
    } else {
      if (proc.zombies.length === 0) {
        return { err: proc.children.size === 0 };
      }
      child = proc.zombies.find((c) => c.status === 'exited');
      if (!child) return { done: false };
    }
    proc.children.delete(child.pid);
    const zi = proc.zombies.indexOf(child);
    if (zi >= 0) proc.zombies.splice(zi, 1);
    this.procs.delete(child.pid);
    return { done: true, pid: child.pid, status: child.waitStatus };
  }
  wakeAll() {
    for (const p of this.procs.values()) {
      if (p.status !== 'blocked') continue;
      if (!p.pending || !p.pending.canRun || p.pending.canRun()) p.status = 'ready';
    }
  }
  pickRunnable() {
    let first = null, next = null;
    const last = this.lastPid || 0;
    for (const p of this.procs.values()) {
      if (p.status !== 'ready') continue;
      if (!first) first = p;
      if (p.pid > last && (!next || p.pid < next.pid)) next = p;
    }
    const p = next || first;
    if (p) this.lastPid = p.pid;
    return p;
  }
  advanceClock() {
    let next = null;
    for (const p of this.procs.values()) {
      if (p.status !== 'blocked' || !p.pending) continue;
      if (p.pending.wakeAt !== undefined && (next === null || p.pending.wakeAt < next)) next = p.pending.wakeAt;
    }
    if (next === null) return false;
    this.clockMs = Math.max(this.clockMs, next);
    return true;
  }
  run() {
    for (;;) {
      this.wakeAll();
      let proc = this.pickRunnable();
      if (!proc) {
        if (this.advanceClock()) continue;
        let live = null;
        for (const p of this.procs.values()) if (p.status !== 'exited') { live = p; break; }
        if (live) {
          throw new Error('wasm scheduler: deadlock: pid ' + live.pid + ' is blocked with no runnable process');
        }
        break;
      }
      this.step(proc);
    }
    return this.exitCode();
  }
  // Same loop, but it yields to the host's event loop regularly: every
  // sliceMs of wall time while processes are runnable, and whenever every
  // process is blocked (host.onIdle).  Yielding is what lets a browser worker
  // (or node) deliver a message or a terminal SIGINT between wasm slices: the
  // host is single-threaded and synchronous inside a wasm call, so a signal
  // can only be handled between slices.  setTimeout(0) is not used because a
  // browser clamps it to 4 ms; the host supplies H.yield (setImmediate or
  // MessageChannel).
  async runAsync() {
    const sliceMs = this.sliceMs;
    const hostNow = () => (this.host.now ? Number(this.host.now()) : Date.now());
    let sliceStart = hostNow();
    for (;;) {
      if (this.host.hasPendingInterrupt && this.host.hasPendingInterrupt()) {
        this.host.applyPendingInterrupt(this);
      }
      this.wakeAll();
      let proc = this.pickRunnable();
      if (!proc) {
        if (this.host.onIdle) {
          const wait = this.host.onIdle(this);
          if (wait) { await wait; sliceStart = hostNow(); continue; }
        }
        if (this.host.hasPendingInterrupt && this.host.hasPendingInterrupt()) {
          this.host.applyPendingInterrupt(this);
          continue;
        }
        if (this.advanceClock()) continue;
        let live = null;
        for (const p of this.procs.values()) if (p.status !== 'exited') { live = p; break; }
        if (live) {
          throw new Error('wasm scheduler: deadlock: pid ' + live.pid + ' is blocked with no runnable process');
        }
        break;
      }
      this.step(proc);
      if (proc.status === 'quantum') {
        // --yield-loops: the wasm code asked for a scheduler slice; give the
        // event loop one turn (so a Ctrl-C or a worker message is delivered)
        // and resume at the loop header from the saved frame.
        if (this.host.yieldToHost) await this.host.yieldToHost();
        if (proc.status === 'quantum') proc.status = 'ready';
        sliceStart = hostNow();
        if (this.host.hasPendingInterrupt && this.host.hasPendingInterrupt()) {
          this.host.applyPendingInterrupt(this);
        }
        continue;
      }
      if (this.host.yieldToHost && hostNow() - sliceStart >= sliceMs) {
        await this.host.yieldToHost();
        sliceStart = hostNow();
        if (this.host.hasPendingInterrupt && this.host.hasPendingInterrupt()) {
          this.host.applyPendingInterrupt(this);
        }
      }
    }
    return this.exitCode();
  }
  step(proc) {
    this.current = proc;
    proc.status = 'running';
    this.host.runProcess(proc);
    this.current = null;
    if (proc.status === 'forking') this.host.completeFork(proc);
    else if (proc.status === 'execing') this.host.completeExec(proc);
  }
  exitCode() {
    if (!this.root) return 0;
    if (this.root.exitSignal) return 128 + this.root.exitSignal;
    return this.root.exitCode & 0xff;
  }
}

globalThis.WasmGenProc = { Scheduler, Process, Pipe, ExitError, TerminateError };
if (typeof module !== 'undefined' && module.exports)
  module.exports = globalThis.WasmGenProc;
