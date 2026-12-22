"""Look at a snapshot of every switch and flag spanning-tree / VLAN problems.

A snapshot is {switch_name: parsed_dict} (see parsers.py) plus the site's
switch list. analyse() returns (topology, findings).

Each finding:
  {"id": "F07", "severity": "HIGH|MEDIUM|LOW|INFO", "switch": name, "port": p,
   "title": short text, "detail": longer text,
   "last": datetime of the most recent occurrence (this computer's local time) or None,
   "last_note": what "last" means, or why there isn't one,
   "fixes": [ {"op": ..., "switch": ..., "port": ..., "vlan": ..., "value": ...}, ... ]}

Fixes are only ever *suggestions*. Nothing here talks to a switch.
"""
import datetime as dt
import re

SEV_ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "INFO": 3}

OP_TEXT = {
    "edge_on": "Make port {port} an edge port (PortFast / edgeport)",
    "edge_off": "Remove the edge setting from port {port}",
    "switch_link": "Set port {port} as a switch link (edge and auto-edge both off)",
    "frame_all": "Let port {port} accept tagged frames (acceptable-frame-type all)",
    "vlan_add_tagged": "Add VLAN {vlan} to port {port} as tagged",
    "vlan_add_untagged": "Add VLAN {vlan} to port {port} as untagged",
    "vlan_remove": "Remove port {port} from VLAN {vlan}",
    "pvid": "Set port {port} native VLAN (PVID) to {value}",
    "stp_priority": "Set the switch's spanning-tree priority to {value}",
    "port_priority": "Set port {port}'s spanning-tree port priority to {value}",
    "bpduguard_on": "Turn on BPDU Guard (protects edge ports from rogue switches)",
    "bounce": "Turn port {port} off and on again (makes a new edge setting take effect)",
}


def describe(fix):
    return OP_TEXT.get(fix["op"], fix["op"]).format(**{k: fix.get(k, "") for k in ("port", "vlan", "value")})


def _fmt_dur(s):
    if s is None:
        return "?"
    s = int(s)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m {s}s"


fmt_dur = _fmt_dur


def switch_clock(text):
    """Parse a switch's 'show clock' (either family) into a naive datetime."""
    if not text:
        return None
    t = re.sub(r"\s+", " ", text)
    for pat, fmt in ((r"(\d{1,2}:\d{2}:\d{2}).*?([A-Z][a-z]{2}) (\d{1,2}) (\d{4})", "%H:%M:%S %b %d %Y"),
                     (r"[A-Z][a-z]{2} ([A-Z][a-z]{2}) (\d{1,2}) (\d{1,2}:\d{2}:\d{2}) (\d{4})", "%b %d %H:%M:%S %Y")):
        m = re.search(pat, t)
        if m:
            try:
                return dt.datetime.strptime(" ".join(m.groups()), fmt)
            except ValueError:
                pass
    return None


# Names that mean "this is the router". Araknis routers are AN-xxx-RT; UniFi
# gateways usually carry the site's name instead, so they're caught below.
MAC_PORT_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
ROUTER_NAME_RE = (r"(?i)(-rt\b|-rt-|router|gateway|firewall|\budm|\buxg|\bucg|\bugw|\busg|dream ?machine|"
                  r"edgerouter|opnsense|pfsense|mikrotik|fortigate|sonicwall)")

# Ubiquiti MAC prefixes (UniFi gateways such as the UDM / UDM Pro / UCG / UXG).
UBIQUITI_OUIS = {
    "00:15:6d", "00:27:22", "04:18:d6", "18:e8:29", "24:5a:4c", "24:a4:3c", "44:d9:e7", "60:22:32",
    "68:72:51", "68:d7:9a", "70:a7:41", "74:83:c2", "74:fa:29", "78:45:58", "78:8a:20", "80:2a:a8",
    "9c:05:d6", "ac:8b:a9", "b4:fb:e4", "d8:b3:70", "dc:9f:db", "e0:63:da", "f0:9f:c2", "f4:92:bf",
    "fc:ec:da",
}


def _looks_like_gateway(n):
    """A neighbour that says it routes (and isn't in the switch list) is the
    gateway if it's a Ubiquiti device or answers on the subnet's .1 address.
    Araknis switches also advertise 'router', so the capability alone isn't enough."""
    if (n.get("chassis") or "")[:8].lower() in UBIQUITI_OUIS:
        return True
    return (n.get("mgmt_ip") or "").endswith(".1")


def build_topology(snap):
    """Work out which ports connect switches to each other."""
    by_mac = {}
    for name, d in snap.items():
        for mac in (d.get("mac"), d.get("stp", {}).get("bridge_mac")):
            if mac:
                by_mac[mac] = name
    links = []        # each: {a, a_port, b, b_port}
    uplinks = {n: {} for n in snap}   # switch -> {port: (peer, peer_port)}
    others = {n: [] for n in snap}    # non-switch LLDP neighbours
    unknown_sw = {n: [] for n in snap}

    def remote_port(name, n, peer):
        """Some switches (AN-920 / FASTPATH) report the far port as a MAC address, not a port
        name. Look it up from the peer's own LLDP entry pointing back at us, so both sides of
        one cable give the same port pair (otherwise one link is drawn twice)."""
        rp = n["remote_port"]
        if not MAC_PORT_RE.match(rp or ""):
            return rp
        back = [m["local"] for m in snap[peer].get("lldp", []) if by_mac.get(m["chassis"]) == name]
        return back[0] if len(back) == 1 else rp

    for name, d in snap.items():
        for n in d.get("lldp", []):
            peer = by_mac.get(n["chassis"])
            if peer and peer != name:
                rp = remote_port(name, n, peer)
                uplinks[name][n["local"]] = (peer, rp)
                key = tuple(sorted([(name, n["local"]), (peer, rp)]))
                if key not in [tuple(sorted([(l["a"], l["a_port"]), (l["b"], l["b_port"])])) for l in links]:
                    links.append({"a": name, "a_port": n["local"], "b": peer, "b_port": rp})
            else:
                caps = (n.get("caps") or "").upper()
                is_ap = "W" in caps
                is_bridge = "B" in caps and not is_ap
                is_router = ("R" in caps and not is_ap and not is_bridge) or bool(
                    re.search(ROUTER_NAME_RE, n.get("sysname") or "")) or \
                    ("R" in caps and not is_ap and _looks_like_gateway(n))
                if is_router:
                    is_ap = is_bridge = False
                entry = dict(n, kind="ap" if is_ap else ("switch" if is_bridge else ("router" if is_router else "device")))
                others[name].append(entry)
                if is_bridge:
                    unknown_sw[name].append(entry)
    # Root ports always lead to another switch, even with no LLDP answer
    for name, d in snap.items():
        rp = d.get("stp", {}).get("root_port")
        if rp and rp not in uplinks[name]:
            uplinks[name][rp] = ("(upstream - not identified)", "")
    root_mac = None
    macs = [d.get("stp", {}).get("root_mac") for d in snap.values() if d.get("stp", {}).get("root_mac")]
    if macs:
        root_mac = max(set(macs), key=macs.count)
    root_switch = by_mac.get(root_mac)
    # levels (hops from root) for the diagram and priority suggestions
    level = {}
    if root_switch:
        level[root_switch] = 0
        frontier = [root_switch]
        while frontier:
            nxt = []
            for s in frontier:
                for l in links:
                    for a, b in ((l["a"], l["b"]), (l["b"], l["a"])):
                        if a == s and b not in level:
                            level[b] = level[s] + 1
                            nxt.append(b)
            frontier = nxt
    for n in snap:
        level.setdefault(n, max(level.values(), default=0) + 1 if root_switch else 0)
    return {"by_mac": by_mac, "links": links, "uplinks": uplinks, "others": others,
            "unknown_switches": unknown_sw, "root_mac": root_mac, "root_switch": root_switch,
            "level": level}


def backup_time(stamp):
    try:
        return dt.datetime.strptime(stamp, "%Y-%m-%d_%H%M%S")
    except (TypeError, ValueError):
        return None


def clock_offset(d, taken):
    """Seconds to add to a time from this switch's clock to get this computer's local time.
    A switch in another time zone (or on UTC) is out by whole quarter hours; anything
    else is clock drift and is corrected exactly."""
    sc = switch_clock(d.get("clock"))
    if not sc or not taken:
        return 0
    off = (taken - sc).total_seconds()
    q = round(off / 900) * 900
    return q if abs(off - q) < 120 else off


NOTE_SETTING = "current setting (no event time)"
NOTE_COUNT = "count only (switch keeps no time)"


def analyse(snap, site_switches=None, unreachable=None, stamp=None, monitor=None, storm=None,
            aps=None, ap_errors=None, prev=None):
    """stamp: the backup's stamp (when it was read), used to turn 'N seconds ago' and the
    switches' own clocks into real times. monitor: (sessions, events) from monitor.load_events;
    monitor events newer than the backup move a finding's 'last seen' forward.
    storm: the latest result of the live broadcast check (storm.latest), if any.
    prev: (stamp, snap) of the previous good backup, if any. Used to spot a switch whose
    'time since topology change' timer reset although its change count didn't go up."""
    topo = build_topology(snap)
    F = []
    taken = backup_time(stamp)
    prev_stamp, prev_snap = prev or (None, {})
    prev_taken = backup_time(prev_stamp)
    gap = (taken - prev_taken).total_seconds() if (taken and prev_taken and taken > prev_taken) else None

    def add(sev, sw, title, detail, port=None, fixes=None, last=None, note=None):
        F.append({"severity": sev, "switch": sw, "port": port, "title": title,
                  "detail": detail, "fixes": fixes or [], "last": last,
                  "last_note": note or ("" if last else NOTE_SETTING), "kind": None})
        return F[-1]

    def t_ago(name, secs):
        return taken - dt.timedelta(seconds=secs) if (taken and secs is not None) else None

    def t_local(name, t):
        return t + dt.timedelta(seconds=clock_offset(snap.get(name, {}), taken)) if t else None

    for name, why in (unreachable or {}).items():
        add("HIGH", name, "Could not read this switch",
            f"{why}. It is left out of every check below, so problems on it won't show.",
            last=taken, note="when the backup tried to read it")

    for name, d in snap.items():
        if d.get("stalls"):
            add("LOW", name, f"The connection to this switch stalled {d['stalls']} time(s) while reading it",
                "The tool logged in again and carried on, but check the raw backup for gaps. If you're "
                "connected over a VPN, this usually means the tunnel drops large packets: lower the VPN's "
                "MTU (for example to 1200) and run the backup again.", last=taken, note="during the backup")

    # ------------------------------------------------------------ STP global
    roots = {n: d["stp"].get("root_mac") for n, d in snap.items() if d.get("stp", {}).get("root_mac")}
    if len(set(roots.values())) > 1:
        add("HIGH", None, "Switches disagree about which switch is the spanning-tree root",
            "; ".join(f"{n} -> {topo['by_mac'].get(m, m)}" for n, m in roots.items()) +
            ". Either the network was changing while it was read, or the switches can't hear "
            "each other's spanning-tree messages. Read it again; if it persists, check the links.")
    for name, d in snap.items():
        stp = d.get("stp", {})
        if stp and stp.get("enabled") is False:
            add("HIGH", name, "Spanning tree is turned off on this switch",
                "With spanning tree off, any loop (a cable plugged in twice) takes the whole network "
                "down. Turn it on in the switch's web page (not automated here).")
    modes = {n: d["stp"].get("mode") for n, d in snap.items() if d.get("stp", {}).get("mode")}
    if any(m == "stp" for m in modes.values()):
        add("MEDIUM", None, "A switch is running old (slow) STP",
            ", ".join(f"{n}: {m}" for n, m in modes.items()) +
            ". Classic STP takes 30-50 s to recover from any change. Use RSTP on every switch.")

    rs = topo["root_switch"]
    core = rs
    if not rs and topo["root_mac"]:
        prio = next((d["stp"].get("root_prio") for d in snap.values() if d["stp"].get("root_mac") == topo["root_mac"]), None)
        add("MEDIUM", None, "The root bridge is not one of the switches in your list",
            f"Root is MAC {topo['root_mac']} (priority {prio}). It could be the router or a switch "
            "that isn't in the list. Add it to the list, or make your core switch the root by "
            "giving it a lower priority (4096).")
        core = max(snap, key=lambda n: (len(topo["uplinks"][n]), -topo["level"].get(n, 9)))
    if rs:
        prio = snap[rs]["stp"].get("bridge_prio")
        if prio is not None and prio >= 32768:
            add("MEDIUM", rs, f"The root switch ({rs}) was elected by default",
                f"Every switch has the default priority ({prio}), so the root was picked by lowest "
                "MAC address. If a switch is replaced or added, the root can move somewhere bad. "
                "Set the core switch to 4096 so it always wins.",
                fixes=[{"op": "stp_priority", "switch": rs, "value": 4096}])
    if core:
        neigh = [l["b"] if l["a"] == core else l["a"] for l in topo["links"] if core in (l["a"], l["b"])]
        cands = [n for n in neigh if snap[n]["stp"].get("bridge_prio") is not None]
        if cands and all(snap[n]["stp"]["bridge_prio"] >= 32768 for n in cands):
            best = max(cands, key=lambda n: len(topo["uplinks"][n]))
            add("LOW", best, "No backup root switch is set",
                f"If {core} goes down, the next root is chosen by MAC address. Giving {best} "
                "priority 8192 makes it the predictable backup.",
                fixes=[{"op": "stp_priority", "switch": best, "value": 8192}])

    for name, d in snap.items():
        stp = d.get("stp", {})
        tc, up, since = stp.get("tc_count"), d.get("uptime_s"), stp.get("tc_since_s")
        # Some Araknis firmware resets the 'time since topology change' timer without counting a
        # change. If the count is the same as in the previous backup, the last real change is
        # the one that backup saw, so use its age instead of the reset timer.
        pst = (prev_snap.get(name) or {}).get("stp", {})
        timer_only = bool(gap and since is not None and since < gap and tc is not None
                          and pst.get("tc_count") == tc and pst.get("tc_since_s") is not None)
        reset_at = since
        if timer_only:
            since = pst["tc_since_s"] + gap
        if tc is not None and up and tc >= 5:      # a few changes after a reboot are normal
            per_day = tc / max(up / 86400, 0.04)
            quiet = since is not None and since > 86400
            tail = (f" The last one was {_fmt_dur(since)} ago, so this may be history from a problem "
                    "that's already fixed. Use monitor mode to confirm it's quiet now." if quiet else "")
            tcl = dict(last=t_ago(name, since), note="last topology change" if since is not None else NOTE_COUNT)
            if per_day > 10:
                f = add("MEDIUM" if quiet else "HIGH", name,
                    f"{tc} topology changes in the {_fmt_dur(up)} since the switch started (about {per_day:.0f} a day)",
                    "Each topology change makes every switch flush its address table, which drops "
                    "AV-over-IP streams and Wi-Fi devices for a few seconds. A healthy network has a "
                    "handful per week. The usual cause is access ports that aren't edge ports." + tail, **tcl)
                f["kind"] = "tc"
            elif per_day > 2:
                f = add("LOW" if quiet else "MEDIUM", name,
                        f"{tc} topology changes in the {_fmt_dur(up)} since the switch started (about {per_day:.1f} a day)",
                        "Higher than expected for a stable network. Check the edge-port findings." + tail, **tcl)
                f["kind"] = "tc"
        if timer_only:
            add("INFO", name, f"The 'time since topology change' timer reset {_fmt_dur(reset_at)} before this "
                              f"backup, but the change count didn't go up (still {tc})",
                f"The count was also {tc} in the previous backup ({prev_stamp}), so no topology change was "
                "counted. The findings use the last counted change instead "
                f"({_fmt_dur(since)} before this backup). Monitor mode shows whether the count moves.",
                last=t_ago(name, reset_at), note="timer reset (switch's own timer)")
        if since is not None and since < 3600:
            add("MEDIUM", name, f"Spanning tree changed {_fmt_dur(since)} ago",
                "Something changed very recently (a cable, a reboot, or an instability). "
                "Use monitor mode to watch for repeats.", last=t_ago(name, since), note="last topology change")["kind"] = "tc"
        hist = stp.get("root_history") or []
        if hist:
            times = [dt.datetime.fromisoformat(h["time"]) for h in hist]
            now = switch_clock(d.get("clock")) or max(times)
            week = [(h, t) for h, t in zip(hist, times) if (now - t).total_seconds() < 7 * 86400]
            foreign = [(h, t) for h, t in week if h["root_mac"] != stp.get("root_mac")]
            if len(foreign) >= 2:
                who = sorted({topo["by_mac"].get(h["root_mac"], h["root_mac"]) for h, _ in foreign})
                last = max(t for _, t in foreign)
                ago = (now - last).total_seconds()
                fresh = ago < 86400
                add("HIGH" if fresh else "MEDIUM", name,
                    f"Another switch briefly took over as root {len(foreign)} times in the last 7 days"
                    f" (last one {_fmt_dur(ago)} ago)",
                    f"Switches that briefly became root: {', '.join(who)}. A switch that claims root for a "
                    "second usually missed the real root's hello messages (overloaded CPU, a broadcast "
                    "storm, or a bad link). Every flip interrupts traffic for a few seconds."
                    + ("" if fresh else " None in the last 24 hours, so whatever caused it may already be "
                       "fixed. Keep monitor mode running to make sure.")
                    + " (Some flips can be planned work, such as replacing or rebooting a switch.)",
                    last=t_local(name, last), note="last root change (switch's root history)")["kind"] = "root"
        logs = d.get("logs", {})
        if (logs.get("severity") or "").lower() in ("critical", "alert", "emergency"):
            add("INFO", name, "This switch only logs critical events",
                "Its log won't show spanning-tree changes, so the counters above are the better "
                "evidence. (The log level can be raised in the switch's web page.)")

    # ------------------------------------------------------------ per port
    for name, d in snap.items():
        fam = d.get("family")
        ups = topo["uplinks"][name]
        bpduguard_needed = False
        auto_edge_ports = []
        for pn, p in d.get("ports", {}).items():
            if re.match(r"(?i)^(po|lag)", pn):
                continue
            is_up = pn in ups
            unknown = [u for u in topo["unknown_switches"][name] if u["local"] == pn]
            if p.get("err_disabled"):
                add("HIGH", name, f"Port {pn} is shut down by the switch (error-disabled)",
                    "Usually BPDU Guard tripped because a switch was plugged into an edge port, or a "
                    "loop was detected. Find what is plugged in there before re-enabling it.", port=pn)
            if is_up:
                peer, pport = ups[pn]
                if p.get("edge_cfg"):
                    add("HIGH", name, f"Uplink {pn} (to {peer} {pport}) is set as an edge port",
                        "Edge ports skip spanning tree's loop check. On a link between switches this "
                        "can cause loops or constant re-convergence. Remove the edge setting.", port=pn,
                        fixes=[{"op": "switch_link", "switch": name, "port": pn}])
                elif p.get("oper_edge"):
                    add("HIGH", name, f"Uplink {pn} (to {peer}) is currently acting as an edge port",
                        "Auto-edge has treated a switch link as an end device. Turn edge and auto-edge "
                        "off on this port.", port=pn,
                        fixes=[{"op": "switch_link", "switch": name, "port": pn}])
                if p.get("tagged") and "untagged" in (p.get("frame_type") or "").lower() and "all" not in (p.get("frame_type") or "").lower():
                    add("HIGH", name, f"Uplink {pn} carries tagged VLANs but only accepts untagged frames",
                        f"Frame type is \"{p['frame_type']}\", so VLANs {p['tagged']} are silently dropped "
                        "on this link. New or reset Araknis AN-320 switches default to this.", port=pn,
                        fixes=[{"op": "frame_all", "switch": name, "port": pn}])
                continue
            routers = [o for o in topo["others"][name] if o["local"] == pn and o["kind"] == "router"]
            if routers:
                continue   # link to the router/gateway: leave it alone
            if unknown:
                u = unknown[0]
                add("MEDIUM", name, f"An unlisted switch is on port {pn}",
                    f"LLDP shows a switch ({u.get('sysname') or u['chassis']}) on {pn} that isn't in your "
                    "list. Add it so it can be checked; don't make this port an edge port.", port=pn)
                continue
            if not p.get("link"):
                if p.get("tagged") and p.get("link") is False:     # None = link state unknown
                    add("INFO", name, f"Port {pn} carries tagged VLANs {p['tagged']} but has no link",
                        "Probably a spare trunk. Fine if intended.", port=pn)
                continue
            # an active port with no LLDP neighbour
            if p.get("tagged") and not any(o["local"] == pn for o in topo["others"][name]):
                if p.get("edge_cfg") is False:
                    add("INFO", name, f"Port {pn} carries tagged VLANs {p['tagged']} but nothing on it answers LLDP",
                        "This is usually the router, or another device that carries VLANs. It isn't "
                        "suggested as an edge port automatically. If it IS the router, making it an edge "
                        "port is safe and stops router reboots counting as topology changes - add that "
                        "by hand in the Actions menu.", port=pn)
                continue
            # Access points and MOTU AVB switches are meant to stay non-edge
            leave_non_edge = p.get("motu") or any(
                o["local"] == pn and o["kind"] == "ap" for o in topo["others"][name])
            if p.get("edge_cfg") is False and leave_non_edge:
                pass
            elif p.get("edge_cfg") is False and fam == "fastpath" and p.get("auto_edge") and not p.get("bpdu_rx"):
                auto_edge_ports.append(pn)
                bpduguard_needed = True
            elif p.get("edge_cfg") is False:
                fixes = [{"op": "edge_on", "switch": name, "port": pn}]
                many = p.get("macs", 0) > 4
                add("MEDIUM", name, f"Access port {pn} is not an edge port",
                    "Every time the device on this port reboots or its cable is moved, spanning tree "
                    "treats it as a topology change and the whole network flushes its address tables. "
                    + ("This port has %d MAC addresses behind it, so it may have a small unmanaged "
                       "switch or AP on it; edge is still correct for an unmanaged switch, but check "
                       "it isn't a managed switch first. " % p["macs"] if many else "")
                    + ("On Araknis, the new setting only takes effect after the port's link drops and "
                       "comes back." if fam == "iss" else ""),
                    port=pn, fixes=fixes)
                bpduguard_needed = True
            elif p.get("edge_cfg") and fam == "iss" and p.get("oper_edge") is False:
                add("LOW", name, f"Port {pn} is set as edge but isn't acting as edge yet",
                    "Araknis applies PortFast only after the link bounces. It will take effect the next "
                    "time the device reboots, or you can bounce the port (the device loses its link "
                    "and, if PoE powered, reboots).", port=pn,
                    fixes=[{"op": "bounce", "switch": name, "port": pn}])
            elif p.get("edge_cfg"):
                bpduguard_needed = True
            if p.get("edge_cfg") and p.get("bpdu_rx"):
                add("LOW", name, f"Edge port {pn} has received spanning-tree messages ({p['bpdu_rx']})",
                    "Something on this port has run spanning tree at some point since the switch "
                    "started (a switch, or a device being tested). Check what's plugged in.", port=pn)
            if p.get("stp_state", "").lower() in ("discarding", "blocking") and p.get("stp_role", "").lower() in ("alternate", "backup"):
                add("INFO", name, f"Port {pn} is blocked by spanning tree",
                    "This is a redundant link and spanning tree is blocking it to prevent a loop. "
                    "Normal if the second link is intentional.", port=pn)
            if p.get("pvid") and p.get("untagged") and p["pvid"] not in p["untagged"]:
                add("LOW", name, f"Port {pn} native VLAN (PVID {p['pvid']}) isn't one of its untagged VLANs {p['untagged']}",
                    "Untagged traffic from the device goes into VLAN %d but replies leave on a "
                    "different VLAN. Usually a mistake." % p["pvid"], port=pn)
        if auto_edge_ports:
            stp = d.get("stp", {})
            churn = (stp.get("tc_since_s") is not None and stp["tc_since_s"] < 3600) or (stp.get("tc_count") or 0) > 50
            ports_txt = ", ".join(sorted(auto_edge_ports, key=lambda x: [int(n) for n in re.findall(r"\d+", x)]))
            if churn:
                add("LOW", name, f"{len(auto_edge_ports)} active port(s) rely on auto-edge, and this switch has topology-change churn",
                    f"Ports {ports_txt} aren't set as edge ports; auto-edge only treats them as edge a few seconds "
                    "after the link comes up, so each link flap there counts as a topology change. With this "
                    "switch showing changes, setting them as edge ports is worth doing.",
                    fixes=[{"op": "edge_on", "switch": name, "port": x} for x in auto_edge_ports])
            else:
                add("INFO", name, f"{len(auto_edge_ports)} active port(s) use auto-edge instead of a fixed edge setting",
                    f"Ports {ports_txt}. Auto-edge works out that nothing on the port runs spanning tree, and this "
                    f"switch's topology-change count is low ({stp.get('tc_count')}), so nothing needs changing. "
                    "(Setting them as edge ports is only worth it if this switch starts showing changes.)")
        if fam == "fastpath" and bpduguard_needed and d["stp"].get("bpduguard_global") is False:
            add("LOW", name, "BPDU Guard is off",
                "With BPDU Guard on, an edge port shuts itself down if someone plugs a switch into it, "
                "instead of letting it disturb spanning tree.",
                fixes=[{"op": "bpduguard_on", "switch": name}])

    # ------------------------------------------------------------ per link
    for l in topo["links"]:
        a, b = snap[l["a"]], snap[l["b"]]
        pa = a["ports"].get(l["a_port"], {})
        pb = b["ports"].get(l["b_port"], {})
        if not pa or not pb:
            continue
        ta, tb = set(pa.get("tagged", [])), set(pb.get("tagged", []))
        ua, ub = set(pa.get("untagged", [])), set(pb.get("untagged", []))
        where = f"{l['a']} {l['a_port']} <-> {l['b']} {l['b_port']}"
        if ua != ub:
            add("HIGH", l["a"], f"Native (untagged) VLAN differs across the link {where}",
                f"{l['a']} sends untagged traffic on VLAN {sorted(ua)}, {l['b']} on {sorted(ub)}. "
                "Traffic leaks between VLANs and spanning tree can misbehave. Fix in the web page "
                "after checking which one is right.", port=l["a_port"])
        for side, mine, theirs, sw, port in ((l["b"], tb, ta, l["b"], l["b_port"]), (l["a"], ta, tb, l["a"], l["a_port"])):
            missing = sorted(theirs - mine - ua - ub)
            for v in missing:
                fx = []
                if v in snap[sw].get("vlans", {}):
                    fx = [{"op": "vlan_add_tagged", "switch": sw, "port": port, "vlan": v}]
                uses = any(v in (p.get("tagged") or []) or v in (p.get("untagged") or []) or p.get("pvid") == v
                           for p in snap[sw].get("ports", {}).values())
                if not fx and not uses:
                    other = l["a"] if sw == l["b"] else l["b"]
                    add("LOW", other, f"VLAN {v} is sent to {sw}, which doesn't use it ({where})",
                        f"{sw} has no VLAN {v} and no port on it, so the VLAN {v} traffic {other} sends down this "
                        f"link is simply dropped. Harmless unless something past {sw} is meant to be on VLAN {v}; "
                        f"if nothing is, removing VLAN {v} from {other}'s end saves sending it there.",
                        port=l["a_port"] if other == l["a"] else l["b_port"])
                    continue
                add("MEDIUM", sw, f"VLAN {v} is tagged on one end of {where} only",
                    f"{sw} {port} doesn't carry VLAN {v}, so devices on VLAN {v} can't reach across this "
                    "link." + ("" if fx else f" VLAN {v} doesn't exist on {sw} yet; create it in the web page first."),
                    port=port, fixes=fx)

    # ------------------------------------------------------------ IGMP
    igmp_seen = any(d.get("igmp") for d in snap.values())
    if igmp_seen:
        vl = {}
        for name, d in snap.items():
            for v, info in (d.get("igmp") or {}).get("vlans", {}).items():
                e = vl.setdefault(int(v), {"snoop": [], "queriers": []})
                if info.get("snooping"):
                    e["snoop"].append(name)
                if info.get("querier") and info.get("snooping"):
                    e["queriers"].append(name)
        any_snoop = False
        for v, e in sorted(vl.items()):
            if e["snoop"]:
                any_snoop = True
            if len(e["queriers"]) > 1:
                add("HIGH", None, f"VLAN {v} has {len(e['queriers'])} IGMP queriers: {', '.join(e['queriers'])}",
                    "Two queriers on one VLAN fight over the role, and multicast streams (AV-over-IP video) "
                    "can drop while they do. Keep exactly one querier per VLAN, normally on the switch the "
                    "AV-over-IP gear is on (or the core), and turn it off on the others.")
            elif e["snoop"] and not e["queriers"]:
                add("HIGH", None, f"VLAN {v} has IGMP snooping on ({', '.join(e['snoop'])}) but no querier",
                    "Without a querier, snooping switches stop forwarding multicast groups after a few "
                    "minutes, so AV-over-IP video and audio streams cut out. Turn the querier on, on exactly "
                    "one switch for this VLAN.")
            elif e["queriers"]:
                add("INFO", None, f"VLAN {v}: one IGMP querier ({e['queriers'][0]}), snooping on {', '.join(e['snoop'])}",
                    "This is the correct setup for multicast (AV-over-IP): exactly one querier per VLAN.")
        if not any_snoop:
            add("INFO", None, "IGMP snooping is off on every switch",
                "Fine if nothing on the network uses multicast. AV-over-IP video (for example Savant AVoIP) "
                "needs IGMP snooping and one querier on the switch the video gear is on.")

    # ------------------------------------------------------------ port health
    for name, d in snap.items():
        up = d.get("uptime_s")
        # Araknis has no link-down counter. Its "transitions to forwarding" counter also rises
        # on every spanning-tree re-convergence, so only a port far above the rest of the
        # switch points at that port itself.
        tr = sorted(p["transitions"] for p in d.get("ports", {}).values()
                    if p.get("link") and p.get("transitions") is not None)
        median = tr[len(tr) // 2] if tr else 0
        for pn, p in d.get("ports", {}).items():
            if not p.get("link"):
                continue
            if p.get("link_downs") is None and p.get("transitions") is not None and up:
                n = p["transitions"]
                if n >= 100 and n > 3 * max(median, 1):
                    who = topo["uplinks"][name].get(pn)
                    what = f" (link to {who[0]})" if who else ""
                    add("LOW", name, f"Port {pn}{what} has started forwarding {n} times since the switch started "
                                     f"{_fmt_dur(up)} ago (most ports on this switch: about {median})",
                        "Far more than the other ports, so something specific to this port: the link dropping "
                        "(cable, jack, transceiver, or a device that keeps rebooting), or, on a switch link, "
                        "repeated spanning-tree renegotiation. Araknis doesn't keep a link-down counter, so use "
                        "monitor mode or the switch's web page to see if it is still happening.", port=pn,
                        note=NOTE_COUNT)
            downs, span = None, None
            ld = (d.get("logs", {}).get("link_down") or {}).get(pn) or {}
            if p.get("link_downs") is not None and p.get("counters_age_s"):
                downs, span = p["link_downs"], p["counters_age_s"]
            if downs and span and downs >= 10:
                per_day = downs / max(span / 86400, 0.04)
                if per_day >= 3:
                    who = topo["uplinks"][name].get(pn)
                    what = f" (link to {who[0]})" if who else ""
                    add("MEDIUM" if per_day >= 10 else "LOW", name,
                        f"Port {pn}{what} has gone down and up {downs} times in {_fmt_dur(span)} (about {per_day:.0f} a day)",
                        "Usually a bad cable, patch lead or jack, a failing transceiver, or a device that keeps "
                        "rebooting. Each drop interrupts whatever is on this port"
                        + ("" if p.get("edge_cfg") else ", and because it isn't an edge port each one is also "
                           "a topology change for the whole network")
                        + ". Re-terminate or swap the cable first.", port=pn,
                        last=t_local(name, _iso(ld.get("last"))),
                        note=(f"last link down in the switch's log ({ld['n']} in the log)" if ld.get("last")
                              else "not in the switch's log (older than the log)"))
            errs = (p.get("rx_err") or 0) + (p.get("tx_err") or 0)
            if errs >= 50:
                add("MEDIUM" if errs >= 1000 else "LOW", name,
                    f"Port {pn} has {errs} receive/transmit errors",
                    "Errors usually mean a damaged cable, a bad termination or a duplex/speed mismatch. "
                    "Check the cable and connectors on this run.", port=pn, note=NOTE_COUNT)

    # ------------------------------------------------------------ numbering
    # ------------------------------------------------------------ broadcast / ARP
    from . import storm as S
    ARP_WHY = ("Every broadcast (nearly all of it is ARP: \"who has this IP?\") is sent to every device "
               "in the VLAN. Small Wi-Fi devices such as lighting, and switch CPUs, struggle when there are "
               "a lot of them: devices drop off Wi-Fi, and switches can miss spanning-tree messages, which "
               "causes root flips. ")
    ROUTER_WHY = ("Araknis routers keep every address they have ever seen in their ARP list and keep asking "
                  "for them, including devices that are long gone. Network scans (OvrC, System Monitor, "
                  "lighting discovery) add to that list. Rebooting the router clears it. ")

    def bc_add(sev, name, pn, rate, how, last, note):
        what, _ = S.describe_port(name, pn, snap, topo)
        router = what.startswith("router")
        add(sev, name, f"Port {pn} ({what}) brings about {rate:.0f} broadcasts a second into the network ({how})",
            ARP_WHY + (ROUTER_WHY if router else "Look at what is on this port: a device in a loop, a "
                       "misbehaving device or a scanner. ")
            + "Wireshark filter to see it: arp.opcode == 1", port=pn, last=last, note=note)

    live_ports = set()
    if storm and storm.get("ports"):
        try:
            st_t = dt.datetime.strptime(storm["time"], "%Y-%m-%d %H:%M:%S")
        except (KeyError, ValueError):
            st_t = None
        net = storm.get("network_rate") or 0
        sev = S.level(net, None, S.NET_MEDIUM, S.NET_HIGH)
        add(sev or "INFO", None,
            f"Every device is receiving about {net:.0f} broadcasts a second"
            + (" - a broadcast (ARP) storm" if sev == "HIGH" else " - higher than it should be" if sev else " - normal"),
            ARP_WHY + "A quiet network is usually under 20 a second. Measured live by the ARP / broadcast storm "
            f"check over {storm.get('interval')} seconds.", last=st_t, note="live broadcast check")
        for r in storm["ports"]:
            if r["switch_link"] or r["switch"] not in snap:
                continue
            live_ports.add((r["switch"], r["port"]))
            sev = S.level(r["rate"], S.PORT_LOW, S.PORT_MEDIUM, S.PORT_HIGH)
            if sev:
                bc_add(sev, r["switch"], r["port"], r["rate"], "measured live", st_t, "live broadcast check")
    for name, d in snap.items():
        up = topo["uplinks"].get(name, {})
        for pn, p in d.get("ports", {}).items():
            if not p.get("link") or pn in up or p.get("rx_bcast") is None or (name, pn) in live_ports:
                continue
            age = p.get("counters_age_s") if d.get("family") == "fastpath" else d.get("uptime_s")
            if not age or age < 3600:
                continue
            rate = p["rx_bcast"] / age
            sev = S.level(rate, S.PORT_LOW, S.PORT_MEDIUM)     # an average is history: at most MEDIUM
            if sev:
                bc_add(sev, name, pn, rate, f"average over {_fmt_dur(age)}", None,
                       "long-term average (run the ARP / broadcast storm check for now)")

    # switch processor (CPU) and memory
    for name, d in snap.items():
        c = d.get("cpu") or {}
        if c.get("pct") is None:
            continue
        fp = d.get("family") == "fastpath"
        hi, med, lo = (90, 75, 60) if fp else (85, 65, 50)
        sev = "HIGH" if c["pct"] >= hi else "MEDIUM" if c["pct"] >= med else "LOW" if c["pct"] >= lo else None
        if sev:
            add(sev, name, f"Switch processor is busy: {c['pct']:.0f}% ({c.get('window')})",
                "The switch's own processor handles spanning tree, LLDP, IGMP and its management login, and it also "
                "has to look at every broadcast (ARP) in its VLANs. When it is busy it can miss or delay "
                "spanning-tree messages (BPDUs), which shows up as root flips or topology changes. "
                + ("Readings on this model are instant samples, so they jump around; the average is what matters. "
                   if not fp else "")
                + "Find what's loading it: a broadcast/ARP storm (Diagnostics > 9), monitoring tools polling it, "
                  "or many logins at once.")
        if c.get("mem_pct") is not None and c["mem_pct"] >= 95:
            add("LOW", name, f"Switch memory is {c['mem_pct']:.0f}% used",
                "Very little free memory left on the switch. A reboot frees it; if it keeps filling up, "
                "report the firmware version to Araknis.")

    # PoE budget per switch
    for name, d in snap.items():
        poe = d.get("poe") or {}
        lim = poe.get("threshold_w") or poe.get("available_w")
        if lim and poe.get("used_w") is not None and poe["used_w"] >= 0.8 * lim:
            add("MEDIUM" if poe["used_w"] >= 0.95 * lim else "LOW", name,
                f"PoE is using {poe['used_w']:.0f} W of its {lim:.0f} W budget",
                "Near the limit the switch stops powering (or won't power up) lower-priority ports. "
                "Move a PoE device to another switch or add an injector.")
        for pn, p in d.get("ports", {}).items():
            if p.get("poe_fault") and p["poe_fault"].lower() not in ("no error", "none", ""):
                add("MEDIUM", name, f"PoE fault on port {pn}: {p['poe_fault']}",
                    "The switch reports a power fault on this port. Check the cable and the powered device.",
                    port=pn)

    # access points (read from the APs themselves, if they were reachable)
    aps = aps or {}
    for n, why in (ap_errors or {}).items():
        add("LOW", None, f"Could not read access point {n}",
            f"{why}. Turn on SSH on the AP (and use the same login as the switches) to include it.")
    for n, a in aps.items():
        c = a.get("clients") or {}
        if a.get("clients_error"):
            add("INFO", None, f"Could not read the Wi-Fi client list of {n}",
                f"{a['clients_error']}. The AP's web login is the same as its SSH login.")
        if c.get("weak", 0) >= 3:
            names = ", ".join(f"{w['name'] or w['mac']} {w['signal']} dBm" for w in c.get("weakest", [])[:3])
            add("LOW", None, f"{c['weak']} Wi-Fi devices on {n} have a weak signal (-75 dBm or lower)",
                f"Weakest: {names}. Weak devices drop out, retry a lot and slow the AP down for everyone. "
                "Move the device or the AP, or add an AP nearer to them (common with Wi-Fi lighting in outdoor "
                "fixtures and behind metal).")
    ups = {n: a.get("uptime_s") for n, a in aps.items() if a.get("uptime_s") is not None}
    if len(ups) >= 3 and taken:
        boots = sorted(ups.values())
        same = [n for n, s in ups.items() if abs(s - boots[len(boots) // 2]) <= 86400]
        if len(same) == len(ups) and boots[-1] < 30 * 86400:
            days_only = all(a.get("uptime_days_only") for a in aps.values() if a.get("uptime_s") is not None)
            span = (f"each up about {min(boots) // 86400} day{'s' if min(boots) // 86400 != 1 else ''}"
                    if days_only and min(boots) == max(boots) else f"up {_fmt_dur(min(boots))} to {_fmt_dur(max(boots))}")
            add("INFO", None, f"All {len(ups)} access points restarted at about the same time ({span})",
                "A switch reboot, a PoE reset or a 'reboot all APs' command (OvrC / OvrC Connect action "
                "commands) does this. Every Wi-Fi device, including Wi-Fi lighting, drops while they restart.",
                last=t_ago(None, max(boots)), note="approximate: the AP reports whole days")
    for n, a in aps.items():
        e = a.get("eth") or {}
        if e.get("rx", 0) > 1000 and (e.get("rx_err", 0) + e.get("tx_err", 0)) > max(100, e["rx"] // 100000):
            add("LOW", a.get("switch"), f"{n} has {e['rx_err'] + e['tx_err']} Ethernet errors on its uplink",
                "Usually the cable, jack or termination to this AP.", port=a.get("port"))

    # monitor-mode events newer than the backup move "last seen" forward
    if monitor:
        for ts, sw, what in monitor[1]:
            try:
                t = dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            k = "root" if what.startswith(("ROOT CHANGED", "root-history")) else (
                "tc" if what.startswith("topology change") else None)
            if not k:
                continue
            for f in F:
                applies = {"root", "tc"} if k == "root" else {"tc"}
                if f["switch"] == sw and f["kind"] in applies \
                        and (f["last"] is None or t > f["last"]):
                    f["last"], f["last_note"] = t, "seen live in monitor mode"
    # most serious first; within a severity, the most recent problem first, untimed ones last
    F.sort(key=lambda f: (SEV_ORDER[f["severity"]], 0 if f["last"] else 1,
                          -(f["last"].timestamp()) if f["last"] else 0, f["switch"] or "", f["port"] or ""))
    for i, f in enumerate(F, 1):
        f["id"] = f"F{i:02d}"
        # AN-210 / AN-310 are read-only here: never offer an automatic fix for them
        f["fixes"] = [x for x in f["fixes"] if snap.get(x["switch"], {}).get("family") != "rtk"]
    return topo, F


def _iso(s):
    try:
        return dt.datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def fmt_last(f, now=None):
    """'2026-12-02 16:32 (1d 15h ago)' or the note when there is no time."""
    t = f.get("last")
    if not t:
        return f.get("last_note") or "-"
    now = now or dt.datetime.now()
    a = (now - t).total_seconds()
    return f"{t:%Y-%m-%d %H:%M}" + (f" ({_fmt_dur(a)} ago)" if a >= 0 else "")


def stp_summary_rows(snap, topo):
    rows = []
    for name, d in snap.items():
        stp, logs = d.get("stp", {}), d.get("logs", {})
        up = d.get("uptime_s")
        tc = stp.get("tc_count")
        rate = f"{tc / max(up / 86400, 0.04):.1f}/day" if (tc is not None and up) else "-"
        span = "-"
        if logs.get("first") and logs.get("last"):
            a, b = dt.datetime.fromisoformat(logs["first"]), dt.datetime.fromisoformat(logs["last"])
            span = f"{a:%b %d %H:%M} to {b:%b %d %H:%M}"
        rows.append({
            "switch": name,
            "role": "ROOT" if stp.get("is_root") else ("root port " + (stp.get("root_port") or "?")),
            "priority": stp.get("bridge_prio"),
            "tc_count": tc if tc is not None else "?",
            "rate": rate,
            "since": _fmt_dur(stp.get("tc_since_s")),
            "root_changes": stp.get("root_changes") if stp.get("root_changes") is not None else "-",
            "log_stp": logs.get("stp_events", 0),
            "log_span": span,
            "log_level": logs.get("severity") or "",
        })
    return rows
