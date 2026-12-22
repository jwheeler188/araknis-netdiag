"""ARP / broadcast storm check (read-only).

Switches don't count ARP on its own, but they do count broadcast frames per port,
and on these networks ARP is nearly all of the broadcast traffic. Every broadcast
is flooded to every device in its VLAN, so the rate that matters is the total
entering the network. Each broadcast enters once, on a port that is *not* a link
between two of your switches (the router, an AP, a device), so:

    broadcasts every device has to handle  ~=  sum of broadcast received on entry ports

The check reads every switch's broadcast counters twice, N seconds apart, and
turns the difference into broadcasts per second per port.
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import time

from . import parsers
from .analysis import build_topology

WRAP = 2 ** 32
ISS_TYPE = {"Gi": "gigabitethernet", "Ex": "extreme-ethernet", "Te": "tengigabitethernet"}

# broadcasts per second reaching every device (whole network)
NET_MEDIUM, NET_HIGH = 50, 200
# broadcasts per second entering on one port
PORT_LOW, PORT_MEDIUM, PORT_HIGH = 20, 50, 200


def _read(cli, fam, ports):
    """{port: (count, time_read)} for the given ports."""
    res = {}
    for pn in ports:
        if fam == "rtk":
            v = parsers.an210.rx_broadcasts(cli.run(f"show interfaces {pn}", timeout=25))
        elif fam == "iss":
            if pn[:2] not in ISS_TYPE:
                continue
            o = cli.run(f"show interfaces {ISS_TYPE[pn[:2]]} {pn[2:]} counters", timeout=25)
            v = parsers.iss_bcast(o).get(pn)
        else:
            o = cli.run(f"show interface {pn}", timeout=25)
            v = parsers.fastpath_bcast(parsers.label_interface(o, pn)).get(pn)
        if v is not None:
            res[pn] = (v, time.time())
    return res


def describe_port(name, pn, snap, topo):
    up = topo["uplinks"].get(name, {})
    if pn in up:
        return f"switch link to {up[pn][0]}", True
    for o in topo["others"].get(name, []):
        if o["local"] == pn:
            who = o.get("sysname") or o["chassis"]
            return f"{'router' if o['kind'] == 'router' else 'AP' if o['kind'] == 'ap' else o['kind']}: {who}" + \
                   (f" ({o['mgmt_ip']})" if o.get("mgmt_ip") else ""), False
    p = snap[name]["ports"].get(pn, {})
    m = p.get("macs")
    return (f"{m} device{'s' if m != 1 else ''}" if m else "device"), False


def run(site, snap, interval, progress=None):
    """Sample twice. Returns a result dict (also saved as JSON in reports/)."""
    topo = build_topology(snap)
    sws = {s["name"]: s for s in site.switches if s["name"] in snap}
    errors = {}

    def one(name):
        d = snap[name]
        # linked ports; if the backup doesn't know a port's link state, read it anyway
        ports = [pn for pn, p in d.get("ports", {}).items() if p.get("link") is not False]
        cli = site.connect(sws[name], timeout=15)
        try:
            if progress:
                progress(name, "first reading")
            a = _read(cli, d["family"], ports)
            wait = interval - (time.time() - min((t for _, t in a.values()), default=time.time()))
            if progress:
                progress(name, f"waiting {max(0, int(wait))}s")
            time.sleep(max(0, wait))
            if progress:
                progress(name, "second reading")
            b = _read(cli, d["family"], ports)
        finally:
            try:
                cli.close()
            except Exception:
                pass
        rates = {}
        for pn in a:
            if pn not in b:
                continue
            (c1, t1), (c2, t2) = a[pn], b[pn]
            delta = c2 - c1
            if delta < 0:
                if c1 > WRAP // 2:
                    delta += WRAP          # 32-bit counter rolled over
                else:
                    continue               # counter was cleared between readings
            if t2 - t1 < 5:
                continue
            rates[pn] = delta / (t2 - t1)
        return rates

    results = {}
    with cf.ThreadPoolExecutor(max_workers=max(1, len(sws))) as ex:
        futs = {ex.submit(one, n): n for n in sws}
        for f in cf.as_completed(futs):
            n = futs[f]
            try:
                results[n] = f.result()
            except Exception as e:
                errors[n] = str(e)[:120]

    rows = []
    for name, rates in results.items():
        for pn, r in rates.items():
            what, is_link = describe_port(name, pn, snap, topo)
            rows.append({"switch": name, "port": pn, "rate": round(r, 1), "what": what, "switch_link": is_link})
    rows.sort(key=lambda x: -x["rate"])
    entry = [r for r in rows if not r["switch_link"]]
    total = round(sum(r["rate"] for r in entry), 1)
    res = {"time": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "interval": interval,
           "network_rate": total, "ports": rows, "errors": errors,
           "switches_read": sorted(results), "switches_total": len(sws)}
    p = site.path("reports", f"storm_{dt.datetime.now():%Y-%m-%d_%H%M%S}.json")
    with open(p, "w") as fh:
        json.dump(res, fh, indent=1)
    res["path"] = p
    return res


def latest(site_dir):
    """Newest check that actually read at least one switch (a run where every
    switch failed is kept on disk as a record, but it isn't a measurement)."""
    d = os.path.join(site_dir, "reports")
    try:
        fs = sorted(f for f in os.listdir(d) if f.startswith("storm_") and f.endswith(".json"))
    except OSError:
        return None
    for f in reversed(fs):
        try:
            with open(os.path.join(d, f)) as fh:
                res = json.load(fh)
        except (OSError, ValueError):
            continue
        if res.get("switches_read"):
            return res
    return None


def level(rate, lo, med, hi=None):
    if hi is not None and rate >= hi:
        return "HIGH"
    if rate >= med:
        return "MEDIUM"
    if lo is not None and rate >= lo:
        return "LOW"
    return None
