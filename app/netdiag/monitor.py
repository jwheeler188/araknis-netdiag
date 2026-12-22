"""Monitor mode: watch spanning tree, switch CPU and ARP load live, and record all of it.

Read-only. Keeps one login open per switch and polls every N seconds.
  - events (root/topology changes, switches not answering, CPU spikes) go to
    <site>/monitor/monitor_<date>.log  (one line per event, tab separated)
  - every reading of every poll goes to an evidence file for that run:
    <site>/monitor/evidence_<date>_<time>.csv  (header lines start with #)
ARP: a VPN is a routed tunnel, so ARP/broadcasts from the site never reach this computer.
The monitor measures them where they happen instead: the broadcast counter on the switch
port the router is plugged into, and (optional) the ARP counters of a Mac on the site
(the Savant host) read over SSH with `netstat -s -p arp` (no sudo, nothing installed).
"""
import datetime as dt
import glob
import os
import re
import sys
import threading
import subprocess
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
    if fam == "rtk":
        return parsers.an210.poll(cli)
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


CPU_CMD = {"fastpath": "show process cpu", "iss": "show system utilization", "rtk": parsers.an210.CPU_CMD}
# CPU event thresholds: FASTPATH = 1-minute average, ISS = instant reading
CPU_ALERT = {"fastpath": 80, "iss": 95, "rtk": 95}


def _cpu(cli, fam):
    o = cli.run(CPU_CMD[fam], timeout=40)
    return parsers.parse_cpu(fam, {CPU_CMD[fam]: o})


def _router_ports(snap, name):
    try:
        from .analysis import build_topology
        topo = build_topology(snap)
    except Exception:
        return []
    return [o["local"] for o in topo["others"].get(name, []) if o.get("kind") == "router"]


def host_arp(target):
    """(arp requests received, total ARP received) from a Mac over SSH, or raise."""
    out = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", target,
                          "netstat -s -p arp"], capture_output=True, text=True, timeout=25).stdout
    m = re.search(r"(\d+) ARP requests received", out)
    if not m:
        raise RuntimeError("no ARP counters (key-based SSH to a Mac needed)")
    t = re.search(r"(\d+) total ARP packets received", out)
    return int(m.group(1)), int(t.group(1)) if t else None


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
        """Wait up to secs; return the key pressed (lower case) or None.
        When the answers are piped in (no keyboard), a line of input still stops it:
        on Mac/Linux it is read as soon as it arrives; the end of the input is ignored."""
        end = time.time() + secs
        if not self.ok:
            if os.name != "nt" and not getattr(self, "eof", False):
                import select
                try:
                    r, _, _ = select.select([sys.stdin], [], [], max(0, end - time.time()))
                except (OSError, ValueError):
                    r = []
                if r:
                    line = sys.stdin.readline()
                    if not line:
                        self.eof = True           # input finished: keep running until the time limit
                    else:
                        return (line.strip()[:1] or "\n").lower()
            time.sleep(max(0, end - time.time()))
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


def run(site, ui, interval=15, by_mac=None, snap=None, arp_host=None, cpu_every=60, wifi_aps=None, wifi_every=60,
        max_minutes=0):
    """max_minutes: stop by itself after this long (0 = run until Q / Enter / Ctrl+C)."""
    by_mac = by_mac or {}
    snap = snap or {}
    names = {}
    for s in site.switches:
        names[s["name"]] = s
    started = dt.datetime.now()
    logp = site.path("monitor", f"monitor_{dt.date.today():%Y-%m-%d}.log")
    logf = open(logp, "a")
    evp = site.path("monitor", f"evidence_{started:%Y-%m-%d_%H%M%S}.csv")
    evf = open(evp, "w")
    stop = threading.Event()
    state = {n: {"status": "connecting"} for n in names}
    host = {"status": "off" if not arp_host else "connecting"}
    wifi = {"status": "off" if not wifi_aps else "connecting", "counts": {}, "last": None, "clients": 0, "ok": 0}
    wifip = site.path("monitor", f"wifi_{dt.date.today():%Y-%m-%d}.log")
    events = []
    clis = {}
    lock = threading.Lock()
    COLS = ["time", "source", "kind", "status", "root", "root_port", "tc_count", "since_last_tc_s",
            "cpu_pct", "cpu_window", "mem_pct", "router_port", "bcast_per_s", "arp_req_per_s", "note"]

    def ev_row(**kw):
        kw.setdefault("time", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        vals = []
        for c in COLS:
            v = kw.get(c, "")
            v = "" if v is None else str(v)
            vals.append('"' + v.replace('"', "'") + '"' if ("," in v or '"' in v) else v)
        with lock:
            if evf.closed:                # a login that was still timing out when the monitor stopped
                return
            evf.write(",".join(vals) + "\n")
            evf.flush()

    # evidence file header: what was watched, from where, how
    hdr = [f"# Araknis NetDiag live monitor evidence - site {site.name}",
           f"# started {started:%Y-%m-%d %H:%M:%S} (this computer's clock, {time.strftime('%Z')}), "
           f"spanning tree every {interval}s, CPU + broadcasts every {max(cpu_every, interval)}s",
           "# read-only: only 'show' commands are sent to the switches"]
    for n, sw in names.items():
        d = snap.get(n) or {}
        hdr.append(f"# switch {n}: {sw.get('ip')} {d.get('model') or sw.get('model') or ''} "
                   f"fw {d.get('firmware') or '?'} ({sw.get('family') or d.get('family') or '?'}); "
                   f"router port(s): {', '.join(_router_ports(snap, n)) or 'none'}")
    hdr.append(f"# ARP host: {arp_host or 'not used'} (netstat -s -p arp, ARP requests received per second)")
    hdr.append("# Wi-Fi clients: " + (f"{len(wifi_aps)} APs every {max(wifi_every, interval)}s "
               "(kind=wifi rows: JOIN / LEAVE / ROAM / BAND / IP, signal in dBm)" if wifi_aps else "not tracked"))
    hdr.append("# bcast_per_s = broadcast frames per second entering on the router port (nearly all ARP)")
    evf.write("\n".join(hdr) + "\n" + ",".join(COLS) + "\n")
    evf.flush()

    def log(sw, what):
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with lock:
            if logf.closed:
                return
            events.append((ts, sw, what))
            logf.write(f"{ts}\t{sw}\t{what}\n")
            logf.flush()
        ev_row(time=ts, source=sw, kind="event", note=what)

    def mac_name(m):
        return by_mac.get(m, m)

    def worker(name):
        sw = names[name]
        fam = sw.get("family")
        prev = None
        rports = _router_ports(snap, name)
        last_cpu, bc_prev, cpu_hot = 0, {}, False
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
                # carry the last CPU / broadcast readings forward between their (slower) polls
                for k in ("cpu", "cpu_window", "mem", "bcast"):
                    if prev and k in prev:
                        r[k] = prev[k]
                extra = {}
                if time.time() - last_cpu >= max(cpu_every, interval) - 1:
                    last_cpu = time.time()
                    try:
                        c = _cpu(clis[name], fam)
                    except Exception:
                        c = None
                    if c:
                        now_pct = c.get("pct_60s", c["pct"]) if fam == "fastpath" else c["pct"]
                        r["cpu"], r["cpu_window"], r["mem"] = now_pct, ("1-minute average" if fam == "fastpath"
                                                                         else "instant"), c.get("mem_pct")
                        hot = now_pct >= CPU_ALERT.get(fam, 90)
                        if hot and not cpu_hot:
                            log(name, f"CPU high: {now_pct:.0f}% ({r['cpu_window']})")
                        cpu_hot = hot
                        extra.update(cpu_pct=f"{now_pct:.1f}", cpu_window=r["cpu_window"], mem_pct=c.get("mem_pct"))
                    if rports:
                        from . import storm
                        try:
                            got = storm._read(clis[name], fam, rports)
                        except Exception:
                            got = {}
                        rates = []
                        for pn, (cnt, tt) in got.items():
                            if pn in bc_prev:
                                c0, t_0 = bc_prev[pn]
                                dlt = cnt - c0 + (storm.WRAP if cnt < c0 and c0 > storm.WRAP // 2 else 0)
                                if dlt >= 0 and tt - t_0 >= 5:
                                    rates.append(dlt / (tt - t_0))
                            bc_prev[pn] = (cnt, tt)
                        if rates:
                            r["bcast"] = round(sum(rates), 1)
                            extra.update(router_port="+".join(rports), bcast_per_s=r["bcast"])
                if prev:
                    if r.get("root") != prev.get("root"):
                        log(name, f"ROOT CHANGED: {mac_name(prev.get('root'))} -> {mac_name(r.get('root'))}")
                    if r.get("root_port") != prev.get("root_port"):
                        log(name, f"root port changed: {prev.get('root_port')} -> {r.get('root_port')}")
                    if r.get("tc") is not None and prev.get("tc") is not None and r["tc"] > prev["tc"]:
                        xt = f" (triggered on {r['tc_port']})" if r.get("tc_port") else ""
                        log(name, f"topology change x{r['tc'] - prev['tc']} (count now {r['tc']}){xt}")
                    if r.get("root_changes") is not None and prev.get("root_changes") is not None \
                            and r["root_changes"] > prev["root_changes"]:
                        log(name, f"root-history counter +{r['root_changes'] - prev['root_changes']} "
                                  f"(a root change happened between polls)")
                    if prev.get("status") != "ok":
                        log(name, "reachable again")
                else:
                    log(name, f"watching: root {mac_name(r.get('root'))}, root port {r.get('root_port')}, "
                              f"topology changes {r.get('tc')}")
                ev_row(source=name, kind="poll", status="ok", root=mac_name(r.get("root")),
                       root_port=r.get("root_port"), tc_count=r.get("tc"), since_last_tc_s=r.get("since"), **extra)
                state[name] = r
                prev = r
            except Exception as e:
                if prev is None or prev.get("status") == "ok":
                    log(name, f"NOT RESPONDING: {e}")
                ev_row(source=name, kind="poll", status="no answer", note=str(e)[:80])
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

    def arp_worker():
        prev = None
        every = max(30, interval)
        while not stop.is_set():
            t0 = time.time()
            try:
                req, _tot = host_arp(arp_host)
                now = time.time()
                if prev and now - prev[1] >= 5 and req >= prev[0]:
                    rate = round((req - prev[0]) / (now - prev[1]), 1)
                    host.update(status="ok", rate=rate, at=time.strftime("%H:%M:%S"))
                    ev_row(source=f"ARP@{arp_host}", kind="arp", status="ok", arp_req_per_s=rate)
                elif not prev:
                    host.update(status="ok", at=time.strftime("%H:%M:%S"))
                if host.get("down"):
                    log(f"ARP@{arp_host}", "host reachable again")
                    host["down"] = False
                prev = (req, now)
            except Exception as e:
                if not host.get("down"):
                    log(f"ARP@{arp_host}", f"cannot read ARP counters: {str(e)[:60]}")
                host.update(status="no answer", down=True)
                ev_row(source=f"ARP@{arp_host}", kind="arp", status="no answer", note=str(e)[:80])
            stop.wait(max(1, every - (time.time() - t0)))

    def wifi_worker():
        from . import apclients
        import concurrent.futures as cf
        webs = {a["name"]: apclients.APWeb(a["ip"], a["user"], a["password"], a.get("kind") or "830")
                for a in wifi_aps}
        prev, down, first = {}, set(), True
        wf = open(wifip, "a")
        every = max(wifi_every, interval)
        while not stop.is_set():
            t0 = time.time()
            per, errs = {}, {}
            with cf.ThreadPoolExecutor(max_workers=min(8, len(webs))) as ex:
                futs = {ex.submit(w.clients): n for n, w in webs.items()}
                for f in cf.as_completed(futs):
                    n = futs[f]
                    try:
                        per[n] = f.result()
                    except Exception as e:
                        errs[n] = str(e)[:60]
            ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            lines = []
            for n, e in errs.items():
                if n not in down:
                    down.add(n)
                    lines.append(("AP", n, f"{n} not answering ({e}) - its clients are kept as last seen"))
            for n in per:
                if n in down:
                    down.discard(n)
                    lines.append(("AP", n, f"{n} answering again"))
            cur = apclients.merge(per)
            if first:
                prev, first = {m: c for m, c in cur.items()}, False
                lines.append(("START", "-", f"tracking {len(cur)} Wi-Fi clients on {len(per)} of {len(webs)} APs"))
            else:
                ev_, prev = apclients.diff(prev, cur, set(per))
                lines += ev_
            for kind, ap, txt in lines:
                wf.write(f"{ts}\t{kind}\t{txt}\n")
                ev_row(time=ts, source=ap, kind="wifi", status=kind, note=txt)
                if kind in ("JOIN", "LEAVE", "ROAM", "BAND", "IP"):
                    wifi["counts"][kind] = wifi["counts"].get(kind, 0) + 1
                    wifi["last"] = f"{ts[11:]} {kind} {txt}"
            wf.flush()
            wifi.update(status="ok" if per else "no answer", clients=len(prev), ok=len(per), total=len(webs),
                        at=time.strftime("%H:%M:%S"))
            stop.wait(max(1, every - (time.time() - t0)))
        wf.close()

    threads = []
    if wifi_aps:
        t = threading.Thread(target=wifi_worker, daemon=True)
        t.start()
        threads.append(t)
    for n in names:
        t = threading.Thread(target=worker, args=(n,), daemon=True)
        t.start()
        threads.append(t)
    if arp_host:
        t = threading.Thread(target=arp_worker, daemon=True)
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
                      f"running {fmt_dur(time.time() - start)}"
                      + (f" of {fmt_dur(max_minutes * 60)}" if max_minutes else ""))
            ui.say("Read-only.  " + ui.bold("Press Q (or Enter) to stop and go back to the menu."))
            ui.say(f"Recording everything to: {evp}")
            ui.say("")
            ui.say(f"{'Switch':<22}{'Status':<10}{'Root bridge':<22}{'Root port':<11}{'TC':>6}  {'Last change':<12}"
                   f"{'CPU':>5} {'Mem':>4}  {'Bcast/s':>8}  {'Polled':<9}")
            ui.say("-" * 116)
            with lock:
                ev = list(events)
            roots = {state[n].get("root") for n in names if state[n].get("root")}
            for n in names:
                s = state[n]
                st = "ok" if s.get("status") == "ok" else (s.get("status") or "")[:9]
                cpu = f"{s['cpu']:.0f}%" if s.get("cpu") is not None else "-"
                mem = f"{s['mem']:.0f}%" if s.get("mem") is not None else "-"
                bc = f"{s['bcast']:.1f}" if s.get("bcast") is not None else "-"
                line = (f"{n[:21]:<22}{st:<10}{str(mac_name(s.get('root')) or '-')[:21]:<22}"
                        f"{str(s.get('root_port') or '-')[:10]:<11}{str(s.get('tc') if s.get('tc') is not None else '-'):>6}  "
                        f"{(fmt_dur(s.get('since')) + ' ago') if s.get('since') is not None else '-':<12}"
                        f"{cpu:>5} {mem:>4}  {bc:>8}  {s.get('at', ''):<9}")
                bad = s.get("status") != "ok"
                ui.say(ui.red(line) if bad else line)
            ui.say(ui.dim("CPU: AN-9xx = 1-minute average, AN-3xx = instant reading (jumps around). "
                          "Bcast/s = broadcasts (ARP) entering from the router port.") if hasattr(ui, "dim") else
                   "CPU: AN-9xx = 1-minute average, AN-3xx = instant reading. Bcast/s = broadcasts entering from the router port.")
            if arp_host:
                hr = host.get("rate")
                ui.say(f"ARP heard by {arp_host}: " + (f"{hr:.1f} ARP requests/s" if hr is not None else
                       ("measuring..." if host.get("status") == "ok" else host.get("status", "-"))))
            if wifi_aps:
                c = wifi["counts"]
                cnt = ", ".join(f"{c[k]} {k.lower()}" for k in ("JOIN", "LEAVE", "ROAM", "BAND", "IP") if c.get(k)) or "no changes yet"
                ui.say(f"Wi-Fi: {wifi.get('clients', 0)} clients on {wifi.get('ok', 0)}/{len(wifi_aps)} APs"
                       f" (polled {wifi.get('at', '-')}) - since start: {cnt}")
                if wifi.get("last"):
                    ui.say(f"  last: {wifi['last'][:110]}")
            if len(roots) > 1:
                ui.say(ui.red("\n!! The switches currently disagree about the root bridge !!"))
            ui.say("")
            ui.say("Recent events (newest last):")
            interesting = [e for e in ev if not e[2].startswith("watching")]
            for ts, sw, what in (interesting[-12:] if interesting else ev[-8:]):
                txt = f"  {ts}  {sw:<20} {what}"
                ui.say(ui.red(txt) if ("ROOT" in what or "NOT RESP" in what) else
                       (ui.yellow(txt) if ("topology" in what or "CPU" in what) else txt))
            if not interesting:
                ui.say(ui.green("  No spanning-tree changes since monitoring started."))
            k = keys.wait(2)
            if k in STOP_KEYS:
                break
            if max_minutes and time.time() - start >= max_minutes * 60:
                with lock:
                    logf.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}\t-\tmonitor stopped: time limit "
                               f"({max_minutes} min) reached\n")
                    logf.flush()
                break
    except KeyboardInterrupt:
        pass
    finally:
        keys.restore()
        stop.set()
        try:
            ui.say("\nStopping monitor (closing logins) ...")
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
            evf.write(f"# stopped {dt.datetime.now():%Y-%m-%d %H:%M:%S}, ran {fmt_dur(time.time() - start)}\n")
            evf.close()
    changes = [e for e in events if not e[2].startswith("watching")]
    return logp, changes, evp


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
