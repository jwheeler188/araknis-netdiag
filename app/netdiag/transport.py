"""Talking to a switch's command line over SSH or Telnet.

One CLI object = one logged-in session. run() sends a command and returns only
that command's output: it waits for the command to be echoed back before it
starts looking for the prompt, so output never "slips" onto the next command
(a problem with Araknis switches, which leave stray prompts in the buffer).
"""
import re
import socket
import time

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[=>]|\x08")
MORE_RE = re.compile(r"(--\s*more\s*--|<--- ?more ?--->|press any key to continue|"
                     r"--More-- or \(q\)uit|next page: space|\(q\)uit)", re.I)
LOGIN_RE = re.compile(r"(user ?name|login|user)\s*:\s*$", re.I)
PASS_RE = re.compile(r"password\s*:\s*$", re.I)
ANY_PROMPT_RE = re.compile(r"(?:^|\n)([^\n]{1,80}?)(\([^)\n]*\))?\s?[>#]\s*$")
CONFIRM_RE = re.compile(r"(\(y/n\)|\[y/n\]|\(yes/no\)|\[yes/no\]|are you sure\??|continue\?|proceed\?)\s*:?\s*$", re.I)
ERROR_RE = re.compile(r"(^|\n)\s*(%|invalid|unrecognized|incomplete command|"
                      r"not exist|error|failed|ambiguous)", re.I)


CUT_MARK = "[!] the switch's pager cut this output short"


class LoginError(Exception):
    pass


class _Telnet:
    """Minimal telnet client (the stdlib telnetlib is gone in Python 3.13)."""
    IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240

    def __init__(self, host, port, timeout):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(0.3)

    def _filter(self, data):
        out = bytearray()
        i = 0
        while i < len(data):
            b = data[i]
            if b == self.IAC and i + 1 < len(data):
                cmd = data[i + 1]
                if cmd in (self.DO, self.DONT, self.WILL, self.WONT) and i + 2 < len(data):
                    opt = data[i + 2]
                    if cmd == self.DO:
                        self.sock.sendall(bytes([self.IAC, self.WONT, opt]))
                    elif cmd == self.WILL:
                        self.sock.sendall(bytes([self.IAC, self.DO if opt in (1, 3) else self.DONT, opt]))
                    i += 3
                    continue
                if cmd == self.SB:
                    end = data.find(bytes([self.IAC, self.SE]), i)
                    i = end + 2 if end != -1 else len(data)
                    continue
                if cmd == self.IAC:
                    out.append(self.IAC)
                i += 2
                continue
            out.append(b)
            i += 1
        return bytes(out)

    def recv(self):
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return b""
        if not data:
            raise ConnectionError("the switch closed the connection")
        return self._filter(data)

    def send(self, text):
        self.sock.sendall(text.encode())

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class NoSSHBanner(LoginError):
    pass


class _SSH:
    def __init__(self, host, port, user, password, timeout):
        try:
            import logging
            import paramiko
            logging.getLogger("paramiko").addHandler(logging.NullHandler())
            logging.getLogger("paramiko").setLevel(logging.CRITICAL)
            logging.getLogger("paramiko").propagate = False
        except ImportError as e:
            raise LoginError(f"SSH needs the 'paramiko' package, which could not be loaded ({e}). "
                             "Re-run the installer, or set this switch to Telnet.")
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self.client.connect(host, port=port, username=user, password=password,
                                timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                                look_for_keys=False, allow_agent=False)
        except paramiko.AuthenticationException:
            self.client.close()
            self.client = self._onscreen_login(paramiko, host, port, user, timeout)
            self.chan = self.client.open_session(timeout=timeout)
            self.chan.get_pty(width=250, height=2000)
            self.chan.invoke_shell()
            self.chan.settimeout(0.3)
            return
        except (paramiko.SSHException, EOFError, ConnectionResetError) as e:
            if "banner" in str(e).lower() or isinstance(e, (EOFError, ConnectionResetError)):
                raise NoSSHBanner("the switch's SSH service accepted the connection but never answered "
                                  "(it's stuck or busy)")
            raise LoginError(f"SSH failed: {e}")
        self.chan = self.client.invoke_shell(width=250, height=2000)
        self.chan.settimeout(0.3)

    @staticmethod
    def _onscreen_login(paramiko, host, port, user, timeout):
        """Some switches (AN-210 / AN-310) refuse the password at the SSH step, let the session
        open without one, and then ask for Username / Password on screen (see CLI._login)."""
        t = None
        try:
            t = paramiko.Transport(socket.create_connection((host, port), timeout=timeout))
            t.banner_timeout = t.auth_timeout = timeout
            t.start_client(timeout=timeout)
            t.auth_none(user)
            if t.is_authenticated():
                return t
        except (paramiko.SSHException, EOFError, OSError):
            pass
        if t is not None:
            t.close()
        raise LoginError("the switch rejected the username or password")

    def recv(self):
        try:
            data = self.chan.recv(65536)
        except socket.timeout:
            return b""
        if not data and self.chan.closed:
            raise ConnectionError("the switch closed the connection")
        return data

    def send(self, text):
        self.chan.send(text)

    def close(self):
        try:
            self.client.close()
        except Exception:
            pass


def _clean(b):
    t = b.decode("utf-8", "replace") if isinstance(b, bytes) else b
    t = re.sub(r"\x1b\[H|\x1b\[2?J", "\n", t)       # cursor-home / clear-screen = new line
    t = ANSI_RE.sub("", t).replace("\x1b", "").replace("\x00", "")
    t = re.sub(r"\r+\n", "\n", t)
    t = re.sub(r"\r(?=\S)", "\n", t).replace("\r", "")  # a bare CR before text starts a new line
    return t


class CLI:
    def __init__(self, ip, username, password, transport="ssh", port=None,
                 enable_password="", timeout=15, transcript=None):
        self.ip = ip
        self.username = username
        self.password = password
        self.transport = transport
        self.port = int(port or (22 if transport == "ssh" else 23))
        self.enable_password = enable_password or ""
        self.timeout = timeout
        self.transcript = transcript  # optional list to append raw text to
        self.base = None
        self.prompt_re = None
        self.conn = None

    # ------------------------------------------------------------------ setup
    def open(self):
        try:
            if self.transport == "ssh":
                self.conn = _SSH(self.ip, self.port, self.username, self.password, self.timeout)
            else:
                self.conn = _Telnet(self.ip, self.port, self.timeout)
        except LoginError:
            raise
        except ConnectionRefusedError:
            other = "Telnet" if self.transport == "ssh" else "SSH"
            raise LoginError(f"{self.transport.upper()} is turned off on this switch "
                             f"(connection refused). Turn it on, or try {other}.")
        except (socket.timeout, TimeoutError):
            raise LoginError("no answer from this address (check the IP, cabling and "
                             "that this computer is on the same network or VPN)")
        except OSError as e:
            raise LoginError(f"could not connect: {e}")
        self._login()
        return self

    def _log(self, text):
        if self.transcript is not None:
            self.transcript.append(text)

    def _read_for(self, seconds):
        out = ""
        end = time.time() + seconds
        while time.time() < end:
            c = self.conn.recv()
            if c:
                t = _clean(c)
                self._log(t)
                out += t
                end = max(end, time.time() + 0.4)
        return out

    def _login(self):
        buf = ""
        sent_user = sent_pass = False
        deadline = time.time() + self.timeout + 10
        nudged = 0
        while time.time() < deadline:
            chunk = self._read_for(1.0)
            buf += chunk
            tail = buf[-200:].rstrip(" ")
            if MORE_RE.search(tail[-60:]):
                self.conn.send(" ")
                continue
            if LOGIN_RE.search(tail):
                if sent_user:
                    raise LoginError("the switch rejected the username or password")
                self.conn.send(self.username + "\r")
                sent_user = True
                buf = ""
                continue
            if PASS_RE.search(tail):
                if sent_pass:
                    raise LoginError("the switch rejected the username or password")
                self.conn.send(self.password + "\r")
                sent_pass = True
                buf = ""
                continue
            if re.search(r"(incorrect|denied|authentication failed|login failed)", tail, re.I):
                raise LoginError("the switch rejected the username or password")
            m = ANY_PROMPT_RE.search(tail)
            if m and not chunk.endswith("\n"):
                self._learn_prompt(m.group(1))
                break
            if not chunk and nudged < 6:
                self.conn.send("\r")
                nudged += 1
        else:
            raise LoginError("logged in but never saw a command prompt")
        # Netgear/FASTPATH: '>' means user mode; go to privileged mode.
        if tail.endswith(">"):
            self.conn.send("enable\r")
            t = self._read_for(1.5)
            if PASS_RE.search(t.rstrip()):
                self.conn.send(self.enable_password + "\r")
                t = self._read_for(1.5)
            m = ANY_PROMPT_RE.search(t.rstrip(" "))
            if m:
                self._learn_prompt(m.group(1))
        self._read_for(0.5)
        if self.base.startswith("("):
            # FASTPATH: turn the pager off for this session only (not saved)
            self.run("terminal length 0", timeout=8)

    def _learn_prompt(self, base):
        base = base.strip()
        if base.startswith("("):            # FASTPATH: "(M4350-24X8F8V) #"
            base = base[:base.find(")") + 1] if ")" in base else base
        else:                               # ISS: "AN-320-SW-R-24-POE#", "...(config)#"
            base = re.sub(r"\(.*$", "", base).strip()
        if not base:
            raise LoginError("could not recognise the switch's command prompt")
        self.base = base
        self.prompt_re = re.compile(r"(?:^|\n)" + re.escape(base) + r"\s?(\([^)\n]*\))?\s?[>#]\s*$")

    # --------------------------------------------------------------- commands
    def run(self, cmd, timeout=60, stop=None, answer_confirm=None):
        """Send one command; return its output (without the echo or the prompt).

        stop: optional regex - once it appears in the output, any pager is quit
              with 'q' (used by monitor mode to cut long outputs short).
        answer_confirm: 'y' or 'n' to answer a (y/n) question; None leaves it.
        """
        self.conn.send(cmd + "\r")
        buf = ""
        start = None
        key = cmd.strip()[:30]
        deadline = time.time() + timeout
        last_data = time.time()
        stopped = False
        paged = False
        cut = False
        while time.time() < deadline:
            c = self.conn.recv()
            if c and paged and re.search(rb"\x1b\[H\x1b\[J|\x1b\[2J", c):
                cut = True        # Araknis fw 1.0.24: the pager clears the screen and drops the rest
            if c:
                t = _clean(c)
                self._log(t)
                buf += t
                last_data = time.time()
                deadline = max(deadline, time.time() + 8)
            if start is None:
                i = buf.find(key)
                if i != -1:
                    nl = buf.find("\n", i)
                    if nl != -1:
                        start = nl + 1
                elif time.time() - last_data > 4 and buf:
                    start = 0  # no echo (some telnet servers) - take everything
            tail = buf[-120:]
            if MORE_RE.search(tail):
                buf = MORE_RE.sub("", buf)
                if stop is not None and start is not None and stop.search(buf[start:]):
                    self.conn.send("q")
                    stopped = True
                    deadline = time.time() + 4   # we have what we need
                else:
                    self.conn.send(" ")
                    paged = True
                continue
            if answer_confirm and CONFIRM_RE.search(buf.rstrip()[-80:]):
                self.conn.send(answer_confirm + "\r")
                buf += "\n"
                continue
            if start is not None and self.prompt_re and self.prompt_re.search(buf[start:].rstrip(" ")):
                out = buf[start:]
                out = self.prompt_re.sub("", out.rstrip(" "))
                if cut and not stopped:
                    out = out.rstrip() + "\n" + CUT_MARK
                return out.strip("\n")
            if not c:
                if stopped and time.time() - last_data > 1.5:
                    break
                time.sleep(0.05)
        out = buf[start or 0:]
        if stopped:
            self.conn.send("\x15")      # clear any half-typed line the pager left
            self._read_for(0.6)
            return out.strip("\n")
        if not stopped:
            out += "\n[!] the switch did not return to its prompt in time - output may be incomplete"
        return out.strip("\n")

    def close(self):
        if not self.conn:
            return
        try:
            self.conn.send("exit\r")
            time.sleep(0.2)
        except Exception:
            pass
        self.conn.close()
        self.conn = None


def classify(text):
    """Tell the two Araknis command sets apart from 'show spanning-tree'.
    fastpath = Araknis AN-9xx / Netgear M4xxx (dotted '.....' fields)
    iss      = Araknis AN-2xx/3xx/4xx ('Root Id  Priority ...' block)"""
    low = text.lower()
    from .an210 import is_rtk
    if is_rtk(text):
        return "rtk"
    if re.search(r"(topology change count|designated root|bridge priority)\s*\.{3,}", low) \
            or "fastpath" in low:
        return "fastpath"
    if re.search(r"root i[d]\b", low) or "bridge is executing" in low \
            or "spanning tree" in low or "spanning-tree" in low:
        return "iss"
    return "unknown"
