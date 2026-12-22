"""Sites, switches, credentials, backups and snapshots on disk.

Working folder layout (chosen by the user at first launch):
  <work>/sites/<site>/site.json           switch list (no passwords)
  <work>/sites/<site>/credentials.json    only if the user chose to save passwords
  <work>/sites/<site>/backups/<stamp>/    raw output + parsed JSON per switch
  <work>/sites/<site>/reports/            analysis text, network diagrams
  <work>/sites/<site>/plans/              approved_plan.json and history
  <work>/sites/<site>/monitor/            monitor-mode logs
  <work>/sites/<site>/changes/            before/after + transcript of every change
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import time
import stat

from . import parsers
from .transport import CLI, LoginError, NoSSHBanner, classify

HOME_CFG = os.path.join(os.path.expanduser("~"), ".araknis_netdiag.json")


def stamp():
    return dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s.strip()).strip("-")
    return s or "site"


def load_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(tmp, path)
    if private:
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass


# ---------------------------------------------------------------- home cfg
def get_home():
    return load_json(HOME_CFG, {}) or {}


def set_home(**kw):
    h = get_home()
    h.update(kw)
    save_json(HOME_CFG, h)


# --------------------------------------------------------------------- site
class Site:
    def __init__(self, work, name):
        self.work = work
        self.name = name
        self.dir = os.path.join(work, "sites", safe_name(name))
        self.cfg_path = os.path.join(self.dir, "site.json")
        self.cred_path = os.path.join(self.dir, "credentials.json")
        cfg = load_json(self.cfg_path, None) or {"name": name, "switches": []}
        self.switches = cfg.get("switches", [])
        self.meta = cfg
        self._session_creds = {}   # name -> (user, password, enable) for this run only
        saved = load_json(self.cred_path, {}) or {}
        for k, v in saved.items():
            self._session_creds[k] = (v.get("username", ""), v.get("password", ""), v.get("enable_password", ""))
        for sub in ("backups", "reports", "plans", "monitor", "changes"):
            os.makedirs(os.path.join(self.dir, sub), exist_ok=True)

    def path(self, *p):
        return os.path.join(self.dir, *p)

    def save(self):
        self.meta["name"] = self.name
        self.meta["switches"] = self.switches
        save_json(self.cfg_path, self.meta)

    # credentials
    def has_creds(self, sw):
        return sw["name"] in self._session_creds

    def set_creds(self, sw_name, user, pw, enable="", remember=False):
        self._session_creds[sw_name] = (user, pw, enable)
        if remember:
            saved = load_json(self.cred_path, {}) or {}
            saved[sw_name] = {"username": user, "password": pw, "enable_password": enable}
            save_json(self.cred_path, saved, private=True)

    def rename_creds(self, old, new):
        if old in self._session_creds:
            self._session_creds[new] = self._session_creds.pop(old)
        saved = load_json(self.cred_path, None)
        if saved and old in saved:
            saved[new] = saved.pop(old)
            save_json(self.cred_path, saved, private=True)

    def drop_creds(self, name):
        self._session_creds.pop(name, None)
        saved = load_json(self.cred_path, None)
        if saved and name in saved:
            del saved[name]
            save_json(self.cred_path, saved, private=True)

    def forget_saved_creds(self):
        if os.path.exists(self.cred_path):
            os.remove(self.cred_path)

    def creds_saved(self):
        return os.path.exists(self.cred_path)

    def connect(self, sw, transcript=None, timeout=15):
        """Log in. If SSH is stuck but Telnet is open, use Telnet for this connection
        (cli.fell_back is then True)."""
        user, pw, en = self._session_creds.get(sw["name"], (sw.get("username", ""), "", ""))
        user = user or sw.get("username", "")
        cli = CLI(sw["ip"], user, pw, transport=sw.get("transport", "ssh"),
                  port=sw.get("port"), enable_password=en, timeout=timeout, transcript=transcript)
        try:
            cli = cli.open()
            cli.fell_back = False
            return cli
        except NoSSHBanner:
            if sw.get("transport", "ssh") != "ssh" or not port_open(sw["ip"], 23):
                raise
            t = CLI(sw["ip"], user, pw, transport="telnet", enable_password=en,
                    timeout=timeout, transcript=transcript).open()
            t.fell_back = True
            return t

    # snapshots
    def backups(self):
        b = os.path.join(self.dir, "backups")
        return sorted([x for x in os.listdir(b) if os.path.isdir(os.path.join(b, x))], reverse=True)

    def backup_has_data(self, st):
        """True if at least one switch was read in this backup."""
        folder = os.path.join(self.dir, "backups", st)
        try:
            return any(f.endswith(".parsed.json") for f in os.listdir(folder))
        except OSError:
            return False

    def failed_attempts(self):
        """Backups newer than the newest good one in which no switch was read."""
        out = []
        for st in self.backups():
            if self.backup_has_data(st):
                break
            out.append(st)
        return out

    def load_snapshot(self, which=None):
        """Return (stamp, {name: parsed}, unreachable) for the newest backup in
        which at least one switch was read (or the named backup). A backup where
        every switch failed is skipped, so it can't hide the last good one."""
        lst = self.backups()
        if not lst:
            return None, {}, {}
        if not which:
            good = [s for s in lst if self.backup_has_data(s)]
            if not good:
                return None, {}, {}
            which = good[0]
        st = which
        folder = os.path.join(self.dir, "backups", st)
        snap = {}
        for f in sorted(os.listdir(folder)):
            if f.endswith(".parsed.json"):
                d = load_json(os.path.join(folder, f), {})
                if d.get("name"):
                    snap[d["name"]] = int_vlan_keys(d)
        summ = load_json(os.path.join(folder, "summary.json"), {}) or {}
        return st, snap, summ.get("unreachable", {})

    def load_clients(self, st):
        """{AP name: [Wi-Fi clients]} saved with a backup (empty for older backups)."""
        folder = os.path.join(self.dir, "backups", st or "")
        out = {}
        if st and os.path.isdir(folder):
            for f in sorted(os.listdir(folder)):
                if f.endswith(".clients.json") and f.startswith("AP_"):
                    out[f[3:-len(".clients.json")]] = load_json(os.path.join(folder, f), [])
        return out

    def load_aps(self, st):
        """({name: parsed AP}, {name: error}) saved with a backup (empty for older backups)."""
        folder = os.path.join(self.dir, "backups", st or "")
        if not st or not os.path.isdir(folder):
            return {}, {}
        aps = {}
        for f in sorted(os.listdir(folder)):
            if f.endswith(".ap.json"):
                d = load_json(os.path.join(folder, f), {})
                if d.get("name"):
                    aps[d["name"]] = d
        summ = load_json(os.path.join(folder, "summary.json"), {}) or {}
        return aps, summ.get("ap_errors", {})


def int_vlan_keys(d):
    """JSON stores dict keys as text; VLAN ids are numbers everywhere else."""
    def fix(m):
        return {int(k) if str(k).isdigit() else k: v for k, v in (m or {}).items()}
    d["vlans"] = fix(d.get("vlans"))
    if isinstance(d.get("igmp"), dict):
        d["igmp"]["vlans"] = fix(d["igmp"].get("vlans"))
    return d


def reparse_backup(site, st):
    """Re-read the raw .txt files of a backup (after a parser update)."""
    folder = os.path.join(site.dir, "backups", st)
    for f in os.listdir(folder):
        if f.endswith(".txt") and not f.endswith("session-log.txt"):
            pj = os.path.join(folder, f[:-4] + ".parsed.json")
            old = load_json(pj, {}) or {}
            fam = old.get("family")
            if not fam:
                continue
            outs = parsers.split_raw(open(os.path.join(folder, f)).read())
            rp = Replay(outs)
            outputs = {c: outs.get(c, "") for c in parsers.COMMANDS.get(fam, [])}
            if fam == "iss":
                collect_iss(rp, outputs)
            elif fam == "fastpath":
                collect_fastpath(rp, outputs)
            elif fam == "rtk":
                parsers.an210.collect(rp, outputs)
            new = parsers.parse(fam, outputs)
            new.update({"name": old.get("name"), "ip": old.get("ip"), "family": fam,
                        "stalls": old.get("stalls", 0)})
            save_json(pj, new)


def port_open(ip, port, timeout=3):
    import socket
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def detect(cli):
    """Work out which command family a logged-in switch speaks."""
    cli.run("terminal length 0", timeout=8)   # harmless where it isn't supported
    txt = cli.run("show spanning-tree", timeout=40)
    fam = classify(txt)
    if fam == "unknown":
        txt += cli.run("show version", timeout=20) + cli.run("show system information", timeout=20)
        fam = classify(txt)
    return fam


ISS_IFTYPES = ("gigabitethernet", "extreme-ethernet", "tengigabitethernet")
ISS_SHORT = {"gigabitethernet": "Gi", "extreme-ethernet": "Ex", "tengigabitethernet": "Te"}


def collect_iss(runner, outputs, progress=None, name=""):
    """Read the per-port and per-VLAN tables from an Araknis ISS switch without
    ever relying on its pager. Adds synthesised outputs under the usual command
    names so the parser doesn't care how they were gathered."""
    def run(c, stop=None):
        return runner.run(c, stop=stop, timeout=30)

    status_lines, vcfg, macs, ports = [], [], [], []
    for itype in ISS_IFTYPES:
        miss = 0
        for n in range(1, 61):
            if progress:
                progress(name, n, 60, f"port {n}")
            o = run(f"show interfaces {itype} 0/{n} status")
            if re.search(r"wrong interface|invalid|not exist|% ", o, re.I) or not re.search(r"^\s*(Gi|Ex|Te)\d", o, re.M):
                miss += 1
                if miss >= 2:
                    break
                continue
            miss = 0
            ports.append((itype, n))
            status_lines += [l.strip() for l in o.splitlines() if re.match(r"^\s*(Gi|Ex|Te)\d\S*\s+\S", l)]
    for itype, n in ports:
        vcfg.append(run(f"show vlan port config interface {itype} 0/{n}", r"Port Mode[^\n]*\n"))
    linked = [l.split()[0] for l in status_lines if re.search(r"\sconnected", l) and "not connected" not in l]
    lldp_ports = set(re.findall(r"^[0-9a-fA-F:.-]{12,}\s+(\S+)\s+\d+", outputs.get("show lldp neighbors", ""), re.M))
    for pn in linked:
        if pn in lldp_ports:
            continue          # a switch/AP link: the MAC count isn't useful and can be huge
        t = {"Gi": "gigabitethernet", "Ex": "extreme-ethernet", "Te": "tengigabitethernet"}[pn[:2]]
        macs.append(run(f"show mac-address-table interface {t} {pn[2:]}", r"(\n\S+\s+\S+\s+\S+.*\n){20}"))
    det = []
    for pn in sorted(lldp_ports):
        if pn[:2] in ("Gi", "Ex", "Te"):
            t = {"Gi": "gigabitethernet", "Ex": "extreme-ethernet", "Te": "tengigabitethernet"}[pn[:2]]
            o = run(f"show lldp neighbors {t} {pn[2:]} detail", r"Management Addresses[\s\S]*?IPv4[^\n]*\n|Extended 802")
            if "Local Intf" not in o:
                o += f"\nLocal Intf                    : {pn}\n"
            det.append(o)
    vl, nxt = [], 1
    for _ in range(64):
        o = run(f"show vlan id {nxt}-4094", r"(Vlan ID[\s\S]*?Status[^\n]*\n)")
        ids = [int(x) for x in re.findall(r"Vlan ID\s*:\s*(\d+)", o)]
        # keep only complete blocks (a block ends with its Status/GVRP line)
        blocks = [b for b in re.split(r"\n-{10,}\n?", o) if re.search(r"Vlan ID", b) and re.search(r"Status\s*:", b)]
        got = [int(re.search(r"Vlan ID\s*:\s*(\d+)", b).group(1)) for b in blocks]
        vl += blocks
        if not got:
            if ids:                         # one huge VLAN block was cut; take it alone
                one = run(f"show vlan id {ids[0]}")
                vl.append(one)
                nxt = ids[0] + 1
                continue
            break
        nxt = max(got) + 1
        if nxt > 4094:
            break
    cnt = []
    for pn in linked:
        t = {"Gi": "gigabitethernet", "Ex": "extreme-ethernet", "Te": "tengigabitethernet"}[pn[:2]]
        cnt.append(run(f"show interfaces {t} {pn[2:]} counters"))
    igv = []
    for vid in sorted({int(x) for x in re.findall(r"Vlan ID\s*:\s*(\d+)", "\n".join(vl))}):
        igv.append(run(f"show ip igmp snooping vlan {vid}"))
    # CPU: the AN-320 only gives an instant reading, so take a few more, 3 s apart
    # (the first one is in COMMANDS). Averaged by parsers.parse_cpu.
    for i in range(2, 6):
        time.sleep(3)
        outputs[f"show system utilization ({i})"] = run("show system utilization")
    outputs["show interfaces counters ports"] = "\n".join(cnt)
    outputs["show ip igmp snooping vlans"] = "\n".join(igv)
    outputs["show interfaces status"] = "Port Status\n" + "\n".join(status_lines)
    outputs["show vlan port config"] = "\n".join(vcfg)
    outputs["show vlan"] = "\n----------------------------------------------------\n".join(vl)
    outputs["show lldp neighbors detail"] = "\n".join("Chassis Id SubType : x\n" + d if not d.lstrip().startswith("Capab") else d for d in det)
    outputs["show mac-address-table"] = "\n".join(macs)


def collect_fastpath(r, outputs):
    """Netgear/FASTPATH extras that have to be read one port or VLAN at a time."""
    det = []
    for m in re.finditer(r"^(\d+/\d+(?:/\d+)?)\s+\d+\s+\S+", outputs.get("show lldp remote-device all", ""), re.M):
        det.append(r.run(f"show lldp remote-device detail {m.group(1)}", timeout=30))
    outputs["show lldp remote-device detail all"] = "\n".join(det)
    # per-port counters for linked ports, and the IGMP querier for each snooped VLAN
    up = parsers.fastpath_up_ports(outputs)
    outputs["show interface ports"] = "\n".join(
        parsers.label_interface(r.run(f"show interface {p}", timeout=20), p) for p in up)
    vids = re.findall(r"^VLAN ID\.+\s*(\d+)", outputs.get("show igmpsnooping", ""), re.M)
    outputs["show igmpsnooping querier vlans"] = "\n".join(
        r.run(f"show igmpsnooping querier vlan {v}", timeout=20) for v in vids)


class Replay:
    """Stands in for a Runner when re-reading a saved backup: each command returns
    what the switch said at backup time, so the collectors rebuild exactly the
    same combined tables as the live backup did."""

    def __init__(self, outs):
        self.outs = outs
        self.stalls = 0

    def run(self, c, stop=None, timeout=None, record=True):
        return self.outs.get(c, "")


class Runner:
    """Runs read-only commands on one switch and records them. If the session
    freezes (seen on Araknis, and on VPNs that drop large packets) it logs in
    again and retries the command once."""

    def __init__(self, site, sw, transcript):
        self.site, self.sw, self.transcript = site, sw, transcript
        self.cli = site.connect(sw, transcript=transcript)
        self.raw = []
        self.stalls = 0

    def run(self, c, stop=None, timeout=45, record=True):
        for attempt in (1, 2):
            try:
                o = self.cli.run(c, timeout=timeout, stop=re.compile(stop) if stop else None)
            except Exception as e:
                o = f"[!] command failed: {e}"
            if "did not return to its prompt" not in o and not o.startswith("[!] command failed"):
                break
            self.stalls += 1
            try:
                self.cli.close()
            except Exception:
                pass
            try:
                self.cli = self.site.connect(self.sw, transcript=self.transcript)
            except Exception as e:
                o += f"\n[!] could not log in again after a stall ({e})"
                break
            o += "\n[!] the session stalled here; logged in again" + (" and retried" if attempt == 1 else "")
        if re.search(r"(invalid (command|input)|unrecognized command|% ?invalid)", o[:300], re.I):
            o = "[not supported on this switch]\n" + o
        if record:
            self.raw += ["=" * 78, f"== {c}", "=" * 78, o, ""]
        return o

    def close(self):
        try:
            self.cli.close()
        except Exception:
            pass


def collect_one(site, sw, folder, progress=None):
    """Log in, run every read-only command, save raw + parsed. Returns (name, parsed|None, error)."""
    name = sw["name"]
    transcript = []
    try:
        r = Runner(site, sw, transcript)
    except LoginError as e:
        return name, None, str(e)
    except Exception as e:
        return name, None, f"connection failed: {e}"
    try:
        fam = sw.get("family") or detect(r.cli)
        if fam == "unknown" or (fam == "iss" and parsers.an210.is_rtk(r.cli.run("show spanning-tree", timeout=40))):
            fam = detect(r.cli)          # an AN-210 / AN-310 saved as the wrong type
        cmds = parsers.COMMANDS.get(fam)
        if not cmds:
            return name, None, ("this doesn't look like a supported Araknis or Netgear switch "
                                "(no spanning-tree output recognised)")
        outputs = {}
        r.raw = [f"# {name}  {sw['ip']}  family={fam}",
                 f"# collected {dt.datetime.now().astimezone().isoformat(timespec='seconds')} "
                 f"(clock of this computer)", ""]
        for i, c in enumerate(cmds, 1):
            if progress:
                progress(name, i, len(cmds), c)
            outputs[c] = r.run(c)
        if fam == "iss":
            collect_iss(r, outputs, progress, name)
        if fam == "fastpath":
            collect_fastpath(r, outputs)
        if fam == "rtk":
            parsers.an210.collect(r, outputs, progress, name)
        if r.stalls:
            r.raw.insert(2, f"# NOTE: the session stalled {r.stalls} time(s) and was re-opened. On a VPN this "
                            "usually means the tunnel drops large packets (lower the VPN MTU).")
        with open(os.path.join(folder, f"{safe_name(name)}.txt"), "w") as f:
            f.write("\n".join(r.raw))
        parsed = parsers.parse(fam, outputs)
        parsed.update({"name": name, "ip": sw["ip"], "family": fam, "stalls": r.stalls})
        save_json(os.path.join(folder, f"{safe_name(name)}.parsed.json"), parsed)
        if sw.get("family") != fam or sw.get("model") != parsed.get("model"):
            sw["family"], sw["model"] = fam, parsed.get("model")
        return name, parsed, None
    except Exception as e:
        return name, None, f"error while reading: {e}"
    finally:
        r.close()
        with open(os.path.join(folder, f"{safe_name(name)}.session-log.txt"), "w") as f:
            f.write("".join(transcript))


def collect_all(site, progress=None, only=None):
    st = stamp()
    folder = os.path.join(site.dir, "backups", st)
    os.makedirs(folder, exist_ok=True)
    targets = [s for s in site.switches if not only or s["name"] in only]
    snap, unreachable = {}, {}
    with cf.ThreadPoolExecutor(max_workers=min(6, max(1, len(targets)))) as ex:
        futs = [ex.submit(collect_one, site, sw, folder, progress) for sw in targets]
        for fu in cf.as_completed(futs):
            name, parsed, err = fu.result()
            if parsed:
                snap[name] = parsed
            else:
                unreachable[name] = err
    ap_errors = {}
    if snap and not only:
        # access points the switches see over LLDP (read-only status pages)
        from . import analysis, apcollect
        try:
            _, ap_errors = apcollect.collect_aps(site, snap, analysis.build_topology(snap), folder, progress)
        except Exception as e:
            ap_errors = {"(all APs)": f"AP read failed: {e}"}
    site.save()
    save_json(os.path.join(folder, "summary.json"),
              {"stamp": st, "switches": [s["name"] for s in targets], "unreachable": unreachable,
               "ap_errors": ap_errors})
    return st, snap, unreachable
