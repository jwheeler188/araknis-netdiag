"""Read-only data pull from Araknis access points (AN-830 / AN-520 / ... menu CLI over SSH).

The APs don't give a Linux shell: SSH lands in a menu ("stat", "sys", "mgmt", ...). We walk
only the status pages below. Nothing else is ever sent - in particular never "reboot",
"kickclient" or anything under "mgmt", which change the AP.

APs are found automatically from the switches' LLDP tables (any neighbour that looks like
an AP and reports a management IP). Optional names come from site.json "aps":
    [{"name": "Living-Room-AP", "ip": "192.0.2.11"}, ...]
Also reads each AP's list of connected Wi-Fi clients over its web API (apclients.py).
Login: an AP's own saved login if there is one, else the site's "APs" login, else the
first switch login (Araknis installs usually share one admin login).
"""
import concurrent.futures as cf
import os
import re
import time

from . import parsers
from .core import save_json, safe_name

# status pages only; "exit" goes back up one menu level
AP_COMMANDS = ["stat", "info", "sysuptime", "etherinfo", "channel2", "channel5", "channel6",
               "exit", "main", "exit"]
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SAFE = {"stat", "info", "sysuptime", "etherinfo", "channel2", "channel5", "channel6", "main", "exit"}


def discover(site, snap, topo):
    """[{name, ip, mac, switch, port}] for every AP the switches see over LLDP."""
    names = {a.get("ip"): a.get("name") for a in site.meta.get("aps", [])}
    found, seen = [], set()
    for sw, others in topo["others"].items():
        for o in others:
            if o.get("kind") != "ap" or not o.get("mgmt_ip") or o["mgmt_ip"] in seen:
                continue
            seen.add(o["mgmt_ip"])
            found.append({"name": names.get(o["mgmt_ip"]) or f"AP {o['mgmt_ip']}", "ip": o["mgmt_ip"],
                          "mac": parsers.norm_mac(o.get("chassis") or ""), "switch": sw, "port": o["local"],
                          "lldp_name": o.get("sysname") or ""})
    for a in site.meta.get("aps", []):          # listed by hand but not seen over LLDP
        if a.get("ip") and a["ip"] not in seen:
            found.append({"name": a.get("name") or f"AP {a['ip']}", "ip": a["ip"], "mac": "",
                          "switch": None, "port": None, "lldp_name": ""})
    return found


def ap_login(site, ap):
    c = site._session_creds
    for key in (ap["name"], "APs"):
        if key in c and c[key][1]:
            return c[key][0], c[key][1]
    for s in site.switches:
        if s["name"] in c and c[s["name"]][1]:
            return c[s["name"]][0] or s.get("username") or "araknis", c[s["name"]][1]
    return None, None


def _read(ch, quiet=1.5, limit=60):
    buf, last, start = b"", time.time(), time.time()
    while time.time() - start < limit:
        if ch.recv_ready():
            buf += ch.recv(65535)
            last = time.time()
        elif time.time() - last > quiet:
            break
        else:
            time.sleep(0.05)
    return ANSI.sub("", buf.decode(errors="replace"))


def collect_ap(site, ap, folder):
    import paramiko
    user, pw = ap_login(site, ap)
    if not pw:
        return ap, None, "no login saved for the APs"
    raw = [f"# {ap['name']}  {ap['ip']}  (Araknis AP menu CLI)"]
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        c.connect(ap["ip"], username=user, password=pw, timeout=15, look_for_keys=False,
                  allow_agent=False, banner_timeout=20, auth_timeout=20)
        ch = c.invoke_shell(width=250, height=5000)
        banner = _read(ch, quiet=2)
        if "Commands Help" not in banner:
            return ap, None, "logged in, but this doesn't look like the Araknis AP menu (SSH turned on?)"
        for cmd in AP_COMMANDS:
            assert cmd in SAFE
            ch.send(cmd + "\n")
            raw.append(f"===== {cmd}\n" + _read(ch, quiet=2.0))
    except paramiko.AuthenticationException:
        return ap, None, "the AP rejected the login"
    except Exception as e:
        return ap, None, f"could not read the AP: {e}"
    finally:
        try:
            c.close()
        except Exception:
            pass
    text = "\n".join(raw)
    fn = f"AP_{safe_name(ap['name'])}"
    with open(os.path.join(folder, fn + ".txt"), "w") as f:
        f.write(text)
    parsed = parsers.parse_ap(text)
    parsed.update({k: ap[k] for k in ("name", "ip", "switch", "port", "lldp_name")})
    parsed["mac"] = parsed.get("mac") or ap.get("mac")
    # connected Wi-Fi clients, from the AP's web API (read-only; a failure here doesn't fail the AP)
    try:
        from . import apclients
        web = apclients.APWeb(ap["ip"], user, pw, apclients.kind_for(parsed.get("model")))
        cl = web.clients()
        save_json(os.path.join(folder, fn + ".clients.json"), cl)
        parsed["clients"] = apclients.summarise(cl)
    except Exception as e:
        parsed["clients_error"] = f"could not read the client list: {str(e)[:80]}"
    save_json(os.path.join(folder, fn + ".ap.json"), parsed)
    return ap, parsed, None


def _subnet(ip):
    return ".".join((ip or "").split(".")[:3])


def collect_aps(site, snap, topo, folder, progress=None):
    aps = discover(site, snap, topo)
    # Some APs (e.g. AN-520-AP-O) advertise an internal address over LLDP. Read the ones on the
    # switches' own subnets first; try an off-subnet LLDP address only if no AP read has its MAC.
    nets = {_subnet(s.get("ip")) for s in site.switches}
    first = [a for a in aps if _subnet(a["ip"]) in nets or not a.get("mac")]
    later = [a for a in aps if a not in first]
    res, errs = {}, {}

    def run(batch):
        with cf.ThreadPoolExecutor(max_workers=max(1, min(6, len(batch)))) as ex:
            futs = [ex.submit(collect_ap, site, a, folder) for a in batch]
            for fu in cf.as_completed(futs):
                ap, parsed, err = fu.result()
                if progress:
                    progress(ap["name"], 1, 1, "AP read" if parsed else "AP failed")
                if parsed:
                    res[ap["name"]] = parsed
                else:
                    errs[ap["name"]] = err
    if first:
        run(first)
    got = {r.get("mac") for r in res.values() if r.get("mac")}
    later = [a for a in later if a["mac"] not in got]
    if later:
        run(later)
    # tie every AP to its switch port by MAC (hand-listed APs aren't found by IP over LLDP)
    by_mac = {a["mac"]: a for a in aps if a.get("mac") and a.get("switch")}
    for n, r in res.items():
        src = by_mac.get(r.get("mac"))
        if src and not r.get("switch"):
            r.update({"switch": src["switch"], "port": src["port"], "lldp_name": src["lldp_name"]})
            save_json(os.path.join(folder, f"AP_{safe_name(n)}.ap.json"), r)
    return res, errs
