(function (global) {
'use strict';
// The controlling terminal's line discipline: termios state, canonical and
// raw mode, echo, signals, and the input/output byte queues.  It is pure
// JavaScript with no dependencies (works in node, in a browser worker and
// inside the vm gate).  The node host or the browser worker only supplies
// bytes (feed) and receives bytes (write) and signals.
//
// This is the C library's side of a tty.  The program sees the same
// tcgetattr/tcsetattr/TIOCGWINSZ behaviour it would see on a real terminal;
// the host never does line editing.

const TERMIOS_SIZE = 60;

// termios flags (Linux values; match vos/programs/busybox/shim/termios.h)
const ISIG = 1, ICANON = 2, ECHO = 8, ECHOE = 16, ECHOK = 32, ECHONL = 64;
const ECHOCTL = 512, ECHOKE = 2048, IEXTEN = 0x8000;
const OPOST = 1, ONLCR = 4;
const INLCR = 0x40, IGNCR = 0x80, ICRNL = 0x100, IXON = 0x400;

// c_cc indices (Linux)
const VINTR = 0, VQUIT = 1, VERASE = 2, VKILL = 3, VEOF = 4, VTIME = 5,
  VMIN = 6, VSWTC = 7, VSTART = 8, VSTOP = 9, VSUSP = 10, VEOL = 11,
  VREPRINT = 12, VDISCARD = 13, VWERASE = 14, VLNEXT = 15, VEOL2 = 16;

class Terminal {
  constructor(opts) {
    opts = opts || {};
    this.rows = Number(opts.rows) || 24;
    this.cols = Number(opts.cols) || 80;
    // Linux pty defaults (tty_std_termios).
    this.iflag = ICRNL | IXON;
    this.oflag = OPOST | ONLCR;
    this.cflag = 0x04bf;  // B38400 | CS8 | CREAD | HUPCL
    this.lflag = ISIG | ICANON | ECHO | ECHOE | ECHOK | ECHOCTL | ECHOKE | IEXTEN;
    this.cc = new Uint8Array(32);
    this.cc[VINTR] = 3;
    this.cc[VQUIT] = 28;
    this.cc[VERASE] = 127;
    this.cc[VKILL] = 21;
    this.cc[VEOF] = 4;
    this.cc[VTIME] = 0;
    this.cc[VMIN] = 1;
    this.cc[VSTART] = 17;
    this.cc[VSTOP] = 19;
    this.cc[VSUSP] = 26;
    this.cc[VREPRINT] = 18;
    this.cc[VWERASE] = 23;
    this.cc[VLNEXT] = 22;
    this.cc[VEOL] = 0;
    this.cc[VEOL2] = 0;

    this.onOutput = opts.write || null;
    this.onSignal = opts.signal || null;
    this._out = [];
    this._lines = [];       // canonical-mode complete lines (or eof markers)
    this._line = [];        // current canonical line
    this._lineWidths = [];  // echo width of every char in _line
    this._raw = [];         // noncanonical byte queue
    this._eof = false;      // hangup: reads return 0 when queues are empty
    this._quoteNext = false;
  }

  snapshot() {
    return {
      iflag: this.iflag, oflag: this.oflag, cflag: this.cflag,
      lflag: this.lflag, cc: Array.from(this.cc)
    };
  }

  setAttr(a) {
    if (!a) return -1;
    this.iflag = a.iflag >>> 0;
    this.oflag = a.oflag >>> 0;
    this.cflag = a.cflag >>> 0;
    this.lflag = a.lflag >>> 0;
    if (a.cc) {
      for (let i = 0; i < 32 && i < a.cc.length; i++)
        this.cc[i] = a.cc[i] & 0xff;
    }
    return 0;
  }

  winsize() {
    return { rows: this.rows, cols: this.cols, x: 0, y: 0 };
  }

  resize(cols, rows) {
    if (cols) this.cols = cols;
    if (rows) this.rows = rows;
  }

  // ---- output ----
  _emit(bytes, fd) {
    if (!bytes.length) return;
    if (this.onOutput) {
      this.onOutput(bytes, fd || 1);
    } else {
      for (let i = 0; i < bytes.length; i++) this._out.push(bytes[i]);
    }
  }

  drainOutput() {
    const b = Uint8Array.from(this._out);
    this._out.length = 0;
    return b;
  }

  // Output written by the program to the tty (and echo): OPOST/ONLCR.
  outputBytes(bytes, fd) {
    if ((this.oflag & OPOST) && (this.oflag & ONLCR)) {
      const out = new Uint8Array(bytes.length * 2);
      let n = 0;
      for (let i = 0; i < bytes.length; i++) {
        const b = bytes[i];
        if (b === 10) { out[n++] = 13; out[n++] = 10; }
        else out[n++] = b;
      }
      this._emit(out.subarray(0, n), fd);
    } else {
      this._emit(Uint8Array.from(bytes), fd);
    }
  }

  _echoByte(b) {
    if (!(this.lflag & ECHO)) return 0;
    // Control characters are echoed as ^X when ECHOCTL is set.
    if ((b < 32 || b === 127) && (this.lflag & ECHOCTL) && b !== 9 && b !== 10) {
      this.outputBytes(Uint8Array.from([94, b === 127 ? 63 : (b ^ 64)]));
      return 2;
    }
    this.outputBytes(Uint8Array.from([b]));
    return 1;
  }

  _echoErase(width) {
    if (!(this.lflag & ECHO)) return;
    if (this.lflag & ECHOE) {
      for (let i = 0; i < width; i++) this.outputBytes(Uint8Array.from([8, 32, 8]));
    }
  }

  // ---- input ----
  feed(bytes) {
    if (!bytes) return;
    for (let i = 0; i < bytes.length; i++) this._feedByte(bytes[i] & 0xff);
  }

  _feedByte(orig) {
    let b = orig;
    if (this._quoteNext) {
      this._quoteNext = false;
      this._acceptByte(b);
      return;
    }
    // Input flags.
    if ((this.iflag & IGNCR) && b === 13) return;
    if ((this.iflag & ICRNL) && b === 13) b = 10;
    else if ((this.iflag & INLCR) && b === 10) b = 13;

    if (this.lflag & ISIG) {
      if (b === this.cc[VINTR]) { this._inputSignal(2, orig); return; }
      if (b === this.cc[VQUIT]) { this._inputSignal(3, orig); return; }
      if (b === this.cc[VSUSP]) { this._inputSignal(20, orig); return; }
    }

    if (this.lflag & ICANON) {
      if (b === this.cc[VEOF]) { this._inputEof(); return; }
      if (b === this.cc[VERASE]) { this._inputErase(); return; }
      if (b === this.cc[VKILL]) { this._inputKill(); return; }
      if (b === this.cc[VWERASE]) { this._inputWerase(); return; }
      if (b === this.cc[VLNEXT] && (this.lflag & IEXTEN)) {
        this._quoteNext = true;
        return;
      }
      if (b === 10 || (this.cc[VEOL] && b === this.cc[VEOL]) ||
          (this.cc[VEOL2] && b === this.cc[VEOL2])) {
        this._line.push(b);
        const w = this._echoByte(b);
        this._lines.push(Uint8Array.from(this._line));
        this._line.length = 0;
        this._lineWidths.length = 0;
        return;
      }
      this._acceptByte(b);
      return;
    }

    this._raw.push(b);
    this._echoByte(b);
  }

  _acceptByte(b) {
    if (this.lflag & ICANON) {
      this._line.push(b);
      this._lineWidths.push(this._echoByte(b));
    } else {
      this._raw.push(b);
      this._echoByte(b);
    }
  }

  _inputSignal(sig, orig) {
    if (this.lflag & ECHO) {
      if (this.lflag & ECHOCTL) this._echoByte(orig);
      else this.outputBytes(Uint8Array.from([orig]));
      // No newline here: the terminal echo is just "^C", and the program
      // (the shell) prints the newline when it handles the signal.  Adding
      // one here doubled the blank line after Ctrl-C at the prompt.
    }
    // INTR/QUIT flush the current input line.
    this._line.length = 0;
    this._lineWidths.length = 0;
    this._pending = [];
    if (this.onSignal) this.onSignal(sig);
  }

  _inputEof() {
    if (this._line.length > 0) {
      this._lines.push(Uint8Array.from(this._line));
      this._line.length = 0;
      this._lineWidths.length = 0;
    } else {
      this._lines.push(new Uint8Array(0));
    }
  }

  _inputErase() {
    if (!this._line.length) return;
    const w = this._lineWidths.pop() || 1;
    this._line.pop();
    this._echoErase(w);
  }

  _inputKill() {
    while (this._line.length) {
      const w = this._lineWidths.pop() || 1;
      this._line.pop();
      this._echoErase(w);
    }
  }

  _inputWerase() {
    while (this._line.length && this._line[this._line.length - 1] === 32) {
      const w = this._lineWidths.pop() || 1;
      this._line.pop();
      this._echoErase(w);
    }
    while (this._line.length && this._line[this._line.length - 1] !== 32) {
      const w = this._lineWidths.pop() || 1;
      this._line.pop();
      this._echoErase(w);
    }
  }

  // ---- reading ----
  hasInput() {
    if (this.lflag & ICANON) return this._lines.length > 0 || this._raw.length > 0;
    return this._raw.length > 0 || this._lines.length > 0;
  }

  // Returns a Uint8Array (possibly empty for EOF), or null when the read must
  // block waiting for more input.  A canonical line longer than maxLen is
  // split: the rest stays queued for the next read.
  read(maxLen) {
    maxLen = maxLen | 0;
    if (maxLen <= 0) return new Uint8Array(0);
    if (this.lflag & ICANON) {
      // Bytes committed while the terminal was in raw mode stay readable.
      if (this._lines.length === 0 && this._raw.length > 0) {
        const n = Math.min(maxLen, this._raw.length);
        return Uint8Array.from(this._raw.splice(0, n));
      }
      if (this._lines.length > 0) {
        const line = this._lines[0];
        if (line.length <= maxLen) { this._lines.shift(); return line; }
        this._lines[0] = line.slice(maxLen);
        return line.slice(0, maxLen);
      }
      if (this._eof) return new Uint8Array(0);
      return null;
    }
    // Complete lines typed while in canonical mode become raw bytes when the
    // program switches the terminal to noncanonical mode.
    if (this._raw.length === 0 && this._lines.length > 0) {
      const line = this._lines.shift();
      for (let i = 0; i < line.length; i++) this._raw.push(line[i]);
    }
    if (this._raw.length > 0) {
      const n = Math.min(maxLen, this._raw.length);
      const out = Uint8Array.from(this._raw.splice(0, n));
      return out;
    }
    if (this._eof) return new Uint8Array(0);
    return null;
  }

  // tcflush(queue): 0 = input (TCIFLUSH), 1 = output (TCOFLUSH), 2 = both.
  flush(queue) {
    queue = queue | 0;
    if (queue === 0 || queue === 2) {
      this._lines.length = 0;
      this._line.length = 0;
      this._lineWidths.length = 0;
      this._raw.length = 0;
    }
    if (queue === 1 || queue === 2) {
      this._out.length = 0;
    }
    return 0;
  }

  // Terminal hangup: no more input; queued input is still delivered, then EOF.
  end() {
    this._eof = true;
  }

  // Test/diagnostic helper: number of buffered input bytes (not counting
  // incomplete canonical lines).
  pendingInput() {
    if (this.lflag & ICANON) {
      let n = 0;
      for (const l of this._lines) n += l.length;
      return n;
    }
    return this._raw.length;
  }
}

global.WasmGenTerm = { Terminal, TERMIOS_SIZE };
})(typeof globalThis !== 'undefined' ? globalThis : this);
