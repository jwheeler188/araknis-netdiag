"""Monitor mode: watch spanning tree on every switch and log every change.

Read-only. Keeps one login open per switch and polls every N seconds.
Logs to <site>/monitor/monitor_<date>.log (one line per event, tab separated).
"""
import datetime as dt
import glob
import os
import re
import sys
import threading
import time

from . import parsers
from .analysis import fmt_dur


def _port_from_id(pid, ports):
    """FASTPATH 'Root Port Identifier 80:09' -> port 0/9 (low byte = port number)."""
    try:
        n = int(pid.split(":")[-1], 16)
    except (ValueError, AttributeError):
        return pid
    for p in ports or []:
        if p.split("/")[-1] == str(n) and (p.startswith("0/") or p.startswith("1/0/")):
            return p
    return pid


def _poll(cli, fam, ports=None):
    out = {}
    for cmd, stop in parsers.MONITOR[fam]:
        out[cmd] = cli.run(cmd, timeout=40, stop=re.compile(stop) if stop else None)
    st = out.get("show spanning-tree", "")
    r = {}
    if fam == "iss":
        m = re.search(r"Root I[dD]\s+Priority\s+(\d+)\s*\n\s*Address\s+(\S+)", st)
        if m:
            r["root"] = parsers.norm_mac(m.group(2))
            r["root_prio"] = int(m.group(1))
        b = re.search(r"Bridge I[dD]\s+Priority\s+(\d+)\s*\n\s*Address\s+(\S+)", st)
        if b and r.get("root") == parsers.norm_mac(b.group(2)):
            r["root_port"] = "(is root)"
        else:
            p = re.search(r"Root I[dD][\s\S]*?\n\s*Port\s+(\S+)", st)
            r["root_port"] = p.group(1) if p else "?"
        det = out.get("show spanning-tree detail", "")
        tc = re.search(r"Number of Topology Changes\s+(\d+)", det)
        r["tc"] = int(tc.group(1)) if tc else None
        s = re.search(r"Time since topology Change\s+(\d+)", det)
        r["since"] = int(s.group(1)) if s else None
    else:
        m = re.search(r"^Designated Root\.+\s*(\S+)", st, re.M)
        if m:
            parts = m.group(1).split(":")
            r["root"] = parsers.norm_mac(":".join(parts[2:]))
        rp = re.search(r"^Root Port Identifier\.+\s*(\S+)", st, re.M)
        r["root_port"] = _port_from_id(rp.group(1), ports) if rp else "?"
        bid = re.search(r"^Bridge Identifier\.+\s*(\S+)", st, re.M)
        if bid and r.get("root") == parsers.norm_mac(bid.group(1)):
            r["root_port"] = "(is root)"
        tc = re.search(r"^Topology Change Count\.+\s*(\d+)", st, re.M)
        r["tc"] = int(tc.group(1)) if tc else None
        r["since"] = parsers._secs_from_words(
            (re.search(r"^Time Since Topology Change\.+\s*(.+)$", st, re.M) or [None, None])[1])
        tp = re.search(r"^Port Triggered TC\.+\s*(\S+)", st, re.M)
        r["tc_port"] = tp.group(1) if tp else None
        rh = re.search(r"Root Changes Counter:\s*(\d+)", out.get("show spanning-tree root-history", ""))
        r["root_changes"] = int(rh.group(1)) if rh else None
    return r


class _Keys:
    """Read single key presses without waiting for Enter (Mac/Linux/Windows).
    Ctrl+C still works as normal while this is active."""

    def __init__(self):
        self.old = None
        self.ok = sys.stdin.isatty()
        if self.ok and os.name != "nt":
            try:
                import termios
                import tty
                self.old = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())
            except Exception:
                self.ok = False

    def wait(self, secs):
        """Wait up to secs; return the key pressed (lower case) or None."""
        end = time.time() + secs
        if not self.ok:
            time.sleep(secs)
            return None
        if os.name == "nt":
            import msvcrt
            while time.time() < end:
                if msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    return ch.lower()
                time.sleep(0.1)
            return None
        import select
        r, _, _ = select.select([sys.stdin], [], [], max(0, end - time.time()))
        if r:
            return os.read(sys.stdin.fileno(), 1).decode(errors="ignore").lower()
        return None

    def restore(self):
        if self.old is not None:
            import termios
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self.old)
            self.old = None


STOP_KEYS = ("q", "\r", "\n", "\x1b")


def run(site, ui, interval=15, by_mac=None, snap=None):
    by_mac = by_mac or {}
    snap = snap or {}
    names = {}
    for s in site.switches:
        names[s["name"]] = s
    logp = site.path("monitor", f"monitor_{dt.date.today():%Y-%m-%d}.log")
    logf = open(logp, "a")
    stop = threading.Event()
    state = {n: {"status": "connecting"} for n in names}
    events = []
    clis = {}
    lock = threading.Lock()

    def log(sw, what):
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with lock:
            events.append((ts, sw, what))
            logf.write(f"{ts}\t{sw}\t{what}\n")
            logf.flush()

    def mac_name(m):
        return by_mac.get(m, m)

    def worker(name):
        sw = names[name]
        fam = sw.get("family")
        prev = None
        while not stop.is_set():
            t0 = time.time()
            try:
                if name not in clis:
                    clis[name] = site.connect(sw, timeout=12)
                    if not fam:
                        from .core import detect
                        fam = detect(clis[name])
                r = _poll(clis[name], fam, list((snap.get(name) or {}).get("ports", {})))
                if r.get("root") is None:
                    raise RuntimeError("no spanning-tree answer")
                r["status"] = "ok"
                r["at"] = time.strftime("%H:%M:%S")
                if prev:
                    if r.get("root") != prev.get("root"):
                        log(name, f"ROOT CHANGED: {mac_name(prev.get('root'))} -> {mac_name(r.get('root'))}")
                    if r.get("root_port") != prev.get("root_port"):
                        log(name, f"root port changed: {prev.get('root_port')} -> {r.get('root_port')}")
                    if r.get("tc") is not None and prev.get("tc") is not None and r["tc"] > prev["tc"]:
                        extra = f" (triggered on {r['tc_port']})" if r.get("tc_port") else ""
                        log(name, f"topology change x{r['tc'] - prev['tc']} (count now {r['tc']}){extra}")
                    if r.get("root_changes") is not None and prev.get("root_changes") is not None \
                            and r["root_changes"] > prev["root_changes"]:
                        log(name, f"root-history counter +{r['root_changes'] - prev['root_changes']} "
                                  f"(a root change happened between polls)")
                    if prev.get("status") != "ok":
                        log(name, "reachable again")
                else:
                    log(name, f"watching: root {mac_name(r.get('root'))}, root port {r.get('root_port')}, "
                              f"topology changes {r.get('tc')}")
                state[name] = r
                prev = r
            except Exception as e:
                if prev is None or prev.get("status") == "ok":
                    log(name, f"NOT RESPONDING: {e}")
                st = dict(prev or {})
                st["status"] = f"no answer ({str(e)[:40]})"
                state[name] = st
                prev = st
                c = clis.pop(name, None)
                if c:
                    try:
                        c.close()
                    except Exception:
                        pass
            stop.wait(max(1, interval - (time.time() - t0)))

    threads = []
    for n in names:
        t = threading.Thread(target=worker, args=(n,), daemon=True)
        t.start()
        threads.append(t)
    start = time.time()
    with lock:
        logf.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}\t-\tmonitor started (every {interval}s)\n")
        logf.flush()
    keys = _Keys()
    try:
        while True:
            ui.clear()
            ui.header(f"MONITOR MODE  -  {site.name}  -  polling every {interval}s  -  "
                      f"running {fmt_dur(time.time() - start)}")
            ui.say("Read-only.  " + ui.bold("Press Q (or Enter) to stop and go back to the menu.") + "   Log: " + logp)
            ui.say("")
            ui.say(f"{'Switch':<22}{'Status':<12}{'Root bridge':<24}{'Root port':<12}{'TC count':>9}  {'Last change':<12}{'Polled':<9}")
            ui.say("-" * 100)
            with lock:
                ev = list(events)
            roots = {state[n].get("root") for n in names if state[n].get("root")}
            for n in names:
                s = state[n]
                st = "ok" if s.get("status") == "ok" else (s.get("status") or "")[:11]
                line = (f"{n[:21]:<22}{st:<12}{str(mac_name(s.get('root')) or '-')[:23]:<24}"
                        f"{str(s.get('root_port') or '-')[:11]:<12}{str(s.get('tc') if s.get('tc') is not None else '-'):>9}  "
                        f"{(fmt_dur(s.get('since')) + ' ago') if s.get('since') is not None else '-':<12}{s.get('at', ''):<9}")
                bad = s.get("status") != "ok"
                ui.say(ui.red(line) if bad else line)
            if len(roots) > 1:
                ui.say(ui.red("\n!! The switches currently disagree about the root bridge !!"))
            ui.say("")
            ui.say("Recent events (newest last):")
            interesting = [e for e in ev if not e[2].startswith("watching")]
            for ts, sw, what in (interesting[-14:] if interesting else ev[-8:]):
                txt = f"  {ts}  {sw:<20} {what}"
                ui.say(ui.red(txt) if ("ROOT" in what or "NOT RESP" in what) else
                       (ui.yellow(txt) if "topology" in what else txt))
            if not interesting:
                ui.say(ui.green("  No spanning-tree changes since monitoring started."))
            k = keys.wait(2)
            if k in STOP_KEYS:
                break
    except KeyboardInterrupt:
        pass
    finally:
        keys.restore()
        stop.set()
        try:
            ui.say("\nStopping monitor (closing logins) ...")
            # give the pollers a moment to finish; they are daemon threads, so a
            # switch that is slow to answer can't hold up the menu
            end = time.time() + 5
            for t in threads:
                t.join(max(0, end - time.time()))
            for c in list(clis.values()):
                try:
                    c.close()
                except Exception:
                    pass
        except KeyboardInterrupt:
            pass
        with lock:
            logf.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}\t-\tmonitor stopped\n")
            logf.close()
    changes = [e for e in events if not e[2].startswith("watching")]
    return logp, changes


def load_events(site_dir):
    """Read every monitor log for a site.
    Returns (sessions, events): sessions = [{"start", "end", "interval", "stopped"}],
    events = [(timestamp, switch, text)] without the 'watching:' start lines."""
    def t(ts):
        try:
            return dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    sessions, events = [], []
    cur = None
    for p in sorted(glob.glob(os.path.join(site_dir, "monitor", "monitor_*.log"))):
        try:
            lines = open(p, errors="replace").read().splitlines()
        except OSError:
            continue
        for ln in lines:
            parts = ln.split("\t", 2)
            if len(parts) != 3 or not t(parts[0]):
                continue
            ts, sw, what = parts
            if sw == "-" and what.startswith("monitor started"):
                m = re.search(r"every (\d+)s", what)
                cur = {"start": ts, "end": ts, "interval": int(m.group(1)) if m else None, "stopped": False}
                sessions.append(cur)
                continue
            if sw == "-" and what.startswith("monitor stopped"):
                if cur:
                    cur["end"], cur["stopped"] = ts, True
                cur = None
                continue
            if what.startswith("watching"):
                # logs from before start/stop markers: a 'watching' line well after the
                # last line seen means a new monitor run
                if cur is None or (t(ts) - t(cur["end"])).total_seconds() > 120 and cur["interval"] is None:
                    cur = {"start": ts, "end": ts, "interval": None, "stopped": False}
                    sessions.append(cur)
                cur["end"] = max(cur["end"], ts)
                continue
            if cur:
                cur["end"] = max(cur["end"], ts)
            events.append((ts, sw, what))
    return sessions, events


def event_kind(what):
    if what.startswith("ROOT CHANGED") or what.startswith("root-history"):
        return "root"
    if what.startswith("root port"):
        return "rootport"
    if what.startswith("topology change"):
        return "tc"
    if what.startswith("NOT RESPONDING"):
        return "down"
    if what.startswith("reachable"):
        return "up"
    return "other"
