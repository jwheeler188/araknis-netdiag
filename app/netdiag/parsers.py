"""Turn raw command output into a normalised description of one switch.

Two command-line families are supported:
  iss      - Araknis AN-2xx / AN-3xx / AN-4xx  (ports shown as Gi0/1)
  fastpath - Araknis AN-9xx and Netgear M4xxx  (ports shown as 0/1 or 1/0/1)

The result of parse() is a plain dict (saved as JSON next to each backup):
  {family, model, firmware, mac, uptime_s, clock,
   stp: {...}, ports: {name: {...}}, vlans: {id: name}, lldp: [...],
   logs: {...}, notes: [...]}
"""
import datetime as dt
import re

# Commands pulled for a backup / diagnostic snapshot. A command the switch
# rejects is simply recorded as rejected; nothing here changes the switch.
COMMANDS = {
    # Araknis ISS: only commands that never trigger the pager. The long tables
    # (ports, VLANs, LLDP detail, MAC table) are read one port / VLAN at a time
    # by core.collect_iss(), because the pager on some Araknis firmware (1.0.24)
    # drops the rest of the output after the first page.
    "iss": [
        "show system information",
        "show clock",
        "show spanning-tree",
        "show spanning-tree detail",
        "show lldp neighbors",
        "show ip igmp snooping globals",
        "show current running-config",
        "show logging",
        "show system utilization",   # CPU + memory (instant reading; more samples in core.collect_iss)
    ],
    "fastpath": [
        "show version",
        "show clock",
        "show spanning-tree",
        "show spanning-tree root-history",
        "show spanning-tree mst port summary 0 all",
        "show spanning-tree interface all",
        "show port status all",
        "show port all",
        "show vlan port all",
        "show lldp remote-device all",
        "show mac-addr-table",
        "show igmpsnooping",
        "show igmpsnooping querier",
        "show running-config",
        "show logging buffered",
        "show poe",                 # PoE models only; others answer "invalid input"
        "show poe port info all",
        "show process cpu",          # CPU (5 s / 60 s / 5 min averages) + memory
    ],
}

from . import an210
COMMANDS["rtk"] = an210.COMMANDS        # Araknis AN-210 / AN-310 (read-only)

# Short commands used by monitor mode (STP only).
MONITOR = {
    "iss": [("show spanning-tree", None),
            ("show spanning-tree detail", r"Time since topology Change[^\n]*\n")],
    "fastpath": [("show spanning-tree", None),
                 ("show spanning-tree root-history", r"Root Bridge Id[^\n]*\n[-\s]+\n[^\n]+\n")],
}


def norm_mac(s):
    s = re.sub(r"[^0-9a-fA-F]", "", s or "")
    if len(s) >= 12:
        s = s[-12:]
        return ":".join(s[i:i + 2] for i in range(0, 12, 2)).lower()
    return (s or "").lower()


def port_key(p):
    """Sort key: Gi0/2 < Gi0/10 ; 1/0/2 < 1/0/10 ; lag/po last."""
    nums = [int(x) for x in re.findall(r"\d+", p)]
    return (0 if re.match(r"(?i)^(gi|te|ex|fa)?\s*\d", p) else 1, nums, p)


def _g(pat, text, flags=re.I | re.M, grp=1):
    m = re.search(pat, text, flags)
    return m.group(grp).strip() if m else None


def _secs_from_words(s):
    """'2 days, 7 hours, 37 mins' or '2 day 1 hr 57 min 15 sec' -> seconds."""
    if not s:
        return None
    total = 0
    found = False
    for n, unit in re.findall(r"(\d+)\s*(day|hour|hr|min|sec)", s, re.I):
        found = True
        n = int(n)
        u = unit.lower()
        total += n * {"day": 86400, "hour": 3600, "hr": 3600, "min": 60, "sec": 1}[u]
    return total if found else None


def expand_ports(text):
    """'Gi0/1, Gi0/2' or 'Gi0/1-4' -> list of port names."""
    out = []
    for tok in re.split(r"[,\s]+", text or ""):
        tok = tok.strip()
        if not tok or tok.lower() in ("none", "-"):
            continue
        m = re.match(r"^([A-Za-z]*\d+/)(\d+)-(?:[A-Za-z]*\d+/)?(\d+)$", tok)
        if m:
            for i in range(int(m.group(2)), int(m.group(3)) + 1):
                out.append(f"{m.group(1)}{i}")
        else:
            out.append(tok)
    return out


def _vlan_list(text):
    """'1,10-11' -> [1, 10, 11]"""
    out = []
    for tok in re.split(r"[,\s]+", text or ""):
        if "-" in tok:
            a, b = tok.split("-", 1)
            if a.isdigit() and b.isdigit():
                out += list(range(int(a), int(b) + 1))
        elif tok.isdigit():
            out.append(int(tok))
    return out


def blank_port():
    return {"link": None, "speed": "", "stp_role": "", "stp_state": "", "edge_cfg": None,
            "oper_edge": None, "auto_edge": None, "bpdu_rx": None, "transitions": None,
            "pvid": None, "frame_type": "", "untagged": [], "tagged": [], "macs": 0,
            "neighbor": None, "motu": False}


# Mark of the Unicorn: the MOTU AVB Switch has no LLDP, so its MAC is the only sign of it
MOTU_OUI = "00:01:f2"


# ===================================================================== ISS
def parse_iss(out):
    d = {"family": "iss", "ports": {}, "vlans": {}, "lldp": [], "notes": [], "stp": {}, "logs": {}}
    si = out.get("show system information", "")
    d["model"] = _g(r"^Switch Name\s*:\s*(.+)$", si) or _g(r"^MOTD\s*:\s*Welcome to\s+(.+)$", si) or "Araknis"
    d["firmware"] = _g(r"^Firmware Version\s*:\s*(.+)$", si)
    d["mac"] = norm_mac(_g(r"^MAC Address\s*:\s*(\S+)", si))
    d["serial"] = _g(r"^Serial Nums?\s*:\s*(\S+)", si)
    d["uptime_s"] = _secs_from_words(_g(r"^System Uptime\s*:\s*(.+)$", si))
    d["clock"] = (out.get("show clock", "") or "").strip()

    st = out.get("show spanning-tree", "")
    det = out.get("show spanning-tree detail", "")
    stp = d["stp"]
    stp["enabled"] = not re.search(r"spanning tree (is )?disabled|stp is disabled|"
                                   r"spanning-tree is not enabled", st + det, re.I)
    stp["mode"] = "rstp" if re.search(r"rapid spanning|rstp", st, re.I) else \
        ("mstp" if re.search(r"\bmst", st, re.I) else ("stp" if st.strip() else ""))
    m = re.search(r"Root I[dD]\s+Priority\s+(\d+)\s*\n\s*Address\s+(\S+)", st)
    if m:
        stp["root_prio"], stp["root_mac"] = int(m.group(1)), norm_mac(m.group(2))
    m = re.search(r"Bridge I[dD]\s+Priority\s+(\d+)\s*\n\s*Address\s+(\S+)", st)
    if m:
        stp["bridge_prio"], stp["bridge_mac"] = int(m.group(1)), norm_mac(m.group(2))
    stp["root_port"] = _g(r"Root I[dD][\s\S]*?\n\s*Port\s+(\S+)", st, re.I)
    if re.search(r"We are the root|This bridge is the root", st, re.I) or \
            (stp.get("root_mac") and stp.get("root_mac") == stp.get("bridge_mac")):
        stp["is_root"] = True
        stp["root_port"] = None
    else:
        stp["is_root"] = False
    tc = _g(r"Number of Topology Changes\s+(\d+)", det)
    stp["tc_count"] = int(tc) if tc else None
    since = _g(r"Time since topology Change\s+(\d+)\s*seconds", det)
    stp["tc_since_s"] = int(since) if since else None
    stp["hello"] = _g(r"Configured Hello time\s+(\d+)", det)
    stp["fwd_delay"] = _g(r"Forward Delay\s+(\d+)", det)
    stp["max_age"] = _g(r"Max Age\s+(\d+)", det)
    stp["bpduguard_global"] = None  # not available on this platform

    ports = d["ports"]

    def P(name):
        return ports.setdefault(name, blank_port())

    for line in st.splitlines():
        m = re.match(r"^((?:Gi|Te|Ex|Fa|po)\S*)\s+(\w+)\s+(\w+)\s+(\d+)\s+(\d+)\s+(\S+)", line.strip())
        if m:
            p = P(m.group(1))
            p["stp_role"], p["stp_state"] = m.group(2), m.group(3)

    for blk in re.split(r"\n(?=Port \d+ \[)", det):
        m = re.match(r"Port \d+ \[(\S+)\] is (\w+)\s*,\s*(\w+)", blk)
        if not m:
            continue
        p = P(m.group(1))
        p["stp_role"], p["stp_state"] = p["stp_role"] or m.group(2), p["stp_state"] or m.group(3)
        pf = _g(r"PortFast is (\w+)", blk)
        oe = _g(r"Oper-Edge is (\w+)", blk)
        ae = _g(r"Auto-Edge is (\w+)", blk)
        p["edge_cfg"] = (pf or "").lower() == "enabled" if pf else None
        p["oper_edge"] = (oe or "").lower() == "enabled" if oe else None
        p["auto_edge"] = (ae or "").lower() == "enabled" if ae else None
        rx = _g(r"BPDUs\s*:\s*sent\s+\d+\s*,\s*rec\w*\s+(\d+)", blk)
        p["bpdu_rx"] = int(rx) if rx else None
        tr = _g(r"Transitions to forwarding State\s*:\s*(\d+)", blk)
        p["transitions"] = int(tr) if tr else None

    for line in out.get("show interfaces status", "").splitlines():
        m = re.match(r"^((?:Gi|Te|Ex|Fa)\S+)\s+(connected|not connected|disabled|err\S*)\s+(\S+)\s+(\S+(?: \S+)?)", line.strip())
        if m:
            p = P(m.group(1))
            p["link"] = m.group(2) == "connected"
            p["status"] = m.group(2)
            p["speed"] = m.group(4).replace(" ", "") if p["link"] else ""

    vtxt = out.get("show vlan", "")
    for blk in re.split(r"\n-{10,}\n?", vtxt):
        vid = _g(r"Vlan ID\s*:\s*(\d+)", blk)
        if not vid:
            continue
        vid = int(vid)
        d["vlans"][vid] = _g(r"^Name\s*:\s*(.*)$", blk) or ""
        mem = re.search(r"Member Ports\s*:\s*([\s\S]*?)\n\s*Untagged Ports", blk)
        unt = re.search(r"Untagged Ports\s*:\s*([\s\S]*?)\n\s*Forbidden Ports", blk)
        members = set(expand_ports(mem.group(1) if mem else ""))
        untagged = set(expand_ports(unt.group(1) if unt else ""))
        for pn in members:
            if pn.lower().startswith("po") and pn not in ports:
                continue
            p = P(pn)
            (p["untagged"] if pn in untagged else p["tagged"]).append(vid)

    pc = out.get("show vlan port config", "")
    for blk in re.split(r"\n(?=Port (?:Gi|Te|Ex|Fa|po)\S*\s*\n)", pc):
        m = re.match(r"Port (\S+)", blk.strip())
        if not m:
            continue
        p = P(m.group(1))
        pv = _g(r"PVID\s*:\s*(\d+)", blk)
        p["pvid"] = int(pv) if pv else p["pvid"]
        p["frame_type"] = _g(r"Acceptable Frame Type\s*:\s*(.+)$", blk) or p["frame_type"]
        p["port_mode"] = _g(r"Port Mode\s*:\s*(.+)$", blk)

    # LLDP: table, then detail for names / management IPs
    for line in out.get("show lldp neighbors", "").splitlines():
        m = re.match(r"^([0-9a-fA-F:.-]{12,})\s+(\S+)\s+\d+\s+(\S*)\s+(\S+)\s*$", line.strip())
        if m:
            d["lldp"].append({"local": m.group(2), "chassis": norm_mac(m.group(1)),
                              "caps": m.group(3), "remote_port": m.group(4),
                              "sysname": "", "mgmt_ip": ""})
    for blk in re.split(r"\n(?=Chassis Id SubType)", out.get("show lldp neighbors detail", "")):
        loc = _g(r"Local Intf\s*:\s*(\S+)", blk)
        if not loc:
            continue
        name = _g(r"System Name\s*:\s*(.*)$", blk) or ""
        ip = _g(r"IPv4\s+(\d+\.\d+\.\d+\.\d+)", blk) or ""
        for n in d["lldp"]:
            if n["local"] == loc:
                n["sysname"], n["mgmt_ip"] = name, ip

    for line in out.get("show mac-address-table", "").splitlines():
        m = re.match(r"^\d+\s+([0-9A-Fa-f:]{17})\s+\S+\s+(?:\S+\s+)?((?:Gi|Te|Ex|Fa|po)\S+)\s*$", line.strip())
        if m:
            P(m.group(2))["macs"] += 1
            if m.group(1).lower().startswith(MOTU_OUI):
                P(m.group(2))["motu"] = True

    rc = out.get("show current running-config", "")
    if re.search(r"Current configuration\s*:\s*0 bytes", rc):
        d["notes"].append("This switch does not show its configuration over the command line "
                          "(\"Current configuration : 0 bytes\"). A restorable config backup has "
                          "to be exported from the switch's web page or OvrC.")

    # IGMP snooping / querier per VLAN (core.collect_iss adds "show ip igmp snooping vlan N")
    g = out.get("show ip igmp snooping globals", "")
    d["igmp"] = {"snooping": bool(re.search(r"IGMP Snooping globally enabled", g, re.I)), "vlans": {}}
    for m in re.finditer(r"Snooping VLAN Configuration for the VLAN (\d+)([\s\S]*?)(?=Snooping VLAN Configuration|\Z)",
                         out.get("show ip igmp snooping vlans", "")):
        b = m.group(2)
        d["igmp"]["vlans"][int(m.group(1))] = {
            "snooping": bool(re.search(r"IGMP Snooping enabled", b, re.I)) and d["igmp"]["snooping"],
            "querier": bool(re.search(r"acting as Querier", b, re.I)),
            "querier_ip": _g(r"Querier IP Address is (\S+)", b) or ""}
    # per-port error counters (core.collect_iss adds them)
    for blk in re.split(r"\n(?=Port\s+InOctet)", out.get("show interfaces counters ports", "")):
        mi = re.search(r"^((?:Gi|Ex|Te)\S+)\s+\d+\s+\d+\s+(\d+)\s+(\d+)", blk, re.M)
        mo = re.search(r"OutOctet[\s\S]*?^((?:Gi|Ex|Te)\S+)\s+\d+\s+\d+\s+(\d+)\s+(\d+)", blk, re.M)
        if mi:
            P(mi.group(1))["rx_err"] = int(mi.group(3))
        if mo:
            P(mo.group(1))["tx_err"] = int(mo.group(3))
    for pn, b in iss_bcast(out.get("show interfaces counters ports", "")).items():
        P(pn)["rx_bcast"] = b
    for m in re.finditer(r"^Port \d+ \[(\S+)\] is [^\n]*\n\s*Port PathCost \d+, Port Priority (\d+)",
                         out.get("show spanning-tree detail", ""), re.M):
        P(m.group(1))["stp_port_prio"] = int(m.group(2))

    lg = out.get("show logging", "")
    d["logs"] = parse_logs(lg, "iss")
    d["logs"]["severity"] = _g(r"Severity logging\s*:\s*(\S+)", lg)
    d["logs"]["buffer"] = _g(r"Buffered size\s*:\s*(.+)$", lg)
    _drop_lags(ports)
    return d


# ================================================================ FASTPATH
def parse_fastpath(out):
    d = {"family": "fastpath", "ports": {}, "vlans": {}, "lldp": [], "notes": [], "stp": {}, "logs": {}}
    v = out.get("show version", "")
    d["model"] = _g(r"^Machine Model\.+\s*(.+)$", v) or _g(r"^System Description\.+\s*(\S+)", v) or "FASTPATH switch"
    d["firmware"] = _g(r"^Software Version\.+\s*(.+)$", v) or _g(r"System Description\.+[^,]*,\s*([\d.]+)", v)
    d["mac"] = norm_mac(_g(r"^Burned In MAC Address\.+\s*(\S+)", v))
    d["serial"] = _g(r"^Serial Number\.+\s*(\S+)", v)
    d["uptime_s"] = None
    d["clock"] = (out.get("show clock", "") or "").strip()

    st = out.get("show spanning-tree", "")
    stp = d["stp"]
    stp["enabled"] = not re.search(r"Spanning Tree Admin Mode\.+\s*Disabled", st + out.get("show running-config", ""), re.I) \
        and not re.search(r"^no spanning-tree\s*$", out.get("show running-config", ""), re.M)
    rc = out.get("show running-config", "")
    mode = _g(r"^spanning-tree forceversion\s+(\S+)", rc)
    stp["mode"] = {"802.1d": "stp", "802.1w": "rstp", "802.1s": "mstp"}.get((mode or "").lower(), "rstp/mstp (default)")
    bp = _g(r"^Bridge Priority\.+\s*(\d+)", st)
    stp["bridge_prio"] = int(bp) if bp else None
    bid = _g(r"^Bridge Identifier\.+\s*(\S+)", st)
    stp["bridge_mac"] = norm_mac(bid) if bid else d["mac"]
    root = _g(r"^Designated Root\.+\s*(\S+)", st)
    if root:
        parts = root.split(":")
        try:
            stp["root_prio"] = int(parts[0] + parts[1], 16) & 0xF000
        except ValueError:
            stp["root_prio"] = None
        stp["root_mac"] = norm_mac(":".join(parts[2:]))
    stp["is_root"] = bool(stp.get("root_mac") and stp.get("root_mac") == stp.get("bridge_mac"))
    tc = _g(r"^Topology Change Count\.+\s*(\d+)", st)
    stp["tc_count"] = int(tc) if tc else None
    stp["tc_since_s"] = _secs_from_words(_g(r"^Time Since Topology Change\.+\s*(.+)$", st))
    stp["tc_port"] = _g(r"^Port Triggered TC\.+\s*(\S+)", st)
    stp["hello"] = _g(r"^Hello Time\.+\s*(\d+)", st)
    stp["fwd_delay"] = _g(r"^Bridge Forwarding Delay\.+\s*(\d+)", st)
    stp["max_age"] = _g(r"^Bridge Max Age\.+\s*(\d+)", st)
    stp["bpduguard_global"] = bool(re.search(r"^spanning-tree bpduguard\s*$", rc, re.M))
    rh = out.get("show spanning-tree root-history", "")
    rcn = _g(r"Root Changes Counter:\s*(\d+)", rh)
    stp["root_changes"] = int(rcn) if rcn else None
    hist = []
    for m in re.finditer(r"^([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){7})\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})", rh, re.M):
        try:
            t = dt.datetime.strptime(re.sub(r"\s+", " ", m.group(2)), "%a %b %d %H:%M:%S %Y")
        except ValueError:
            continue
        hist.append({"root": m.group(1).lower(), "root_mac": norm_mac(":".join(m.group(1).split(":")[2:])),
                     "time": t.isoformat()})
    stp["root_history"] = hist

    ports = d["ports"]

    def P(name):
        return ports.setdefault(name, blank_port())

    for line in out.get("show spanning-tree mst port summary 0 all", "").splitlines():
        m = re.match(r"^(\d+/\d+(?:/\d+)?)\s+(Enabled|Disabled)\s+(?:\S+\s+)?(Forwarding|Discarding|Disabled|Learning|Blocking|Listening|Manual forwarding)\s+(\w+)", line.strip())
        if m:
            p = P(m.group(1))
            p["stp_port_enabled"] = m.group(2) == "Enabled"
            p["stp_state"], p["stp_role"] = m.group(3), m.group(4)

    ps = out.get("show port status all", "")
    if not re.search(r"^\s*\d+/\d+", ps, re.M):
        ps = out.get("show port all", "")      # newer firmware (e.g. AN-920) rejects 'show port status all'
    for line in ps.splitlines():
        m = re.match(r"^(\d+/\d+(?:/\d+)?)\s+(.*)$", line.strip())
        if not m:
            continue
        p = P(m.group(1))
        rest = m.group(2)
        p["link"] = bool(re.search(r"\bUp\b", rest))
        sp = re.search(r"(\d+[GTM]?\S*\s+(?:Full|Half))", rest)
        p["speed"] = sp.group(1).replace(" Full", "").replace(" Half", "/half") if (sp and p["link"]) else ""
        if re.search(r"D-Disable|Diag Disabled|Err", rest, re.I):
            p["err_disabled"] = True

    for blk in re.split(r"\n(?=Interface:\s*\S+)", out.get("show spanning-tree interface all", "")):
        pn = _g(r"Interface:\s*(\S+)", blk)
        if not pn:
            continue
        p = P(pn)
        ae = _g(r"^Auto Edge\.+\s*(\S+)", blk)
        p["auto_edge"] = (ae or "").upper() == "TRUE" if ae else None
        bge = _g(r"^BPDU Guard Effect\.+\s*(\S+)", blk)
        p["bpdu_guard_effect"] = bge
        rx = 0
        for k in ("STP", "RSTP", "MSTP"):
            n = _g(rf"^{k} BPDUs Received\.+\s*(\d+)", blk)
            rx += int(n) if n else 0
        p["bpdu_rx"] = rx

    for line in out.get("show vlan port all", "").splitlines():
        m = re.match(r"^(\d+/\d+(?:/\d+)?)\s+(\d+)\s+(\d+)\s+(Admit All|Admit Only VLAN Tagged|Admit Only Untagged|VLAN Only|Untagged Only|\S+(?: \S+)?)\s", line.strip())
        if m:
            p = P(m.group(1))
            p["pvid"] = int(m.group(2))
            p["frame_type"] = m.group(4)

    # Running config: edge ports and VLAN membership (defaults: untagged VLAN 1)
    vids = {1}
    for m in re.finditer(r"^vlan\s+([\d,\-]+)\s*$", rc, re.M):
        vids.update(_vlan_list(m.group(1)))
    for m in re.finditer(r'^vlan name\s+(\d+)\s+"?([^"\n]*)"?', rc, re.M):
        d["vlans"][int(m.group(1))] = m.group(2)
    for vid in vids:
        d["vlans"].setdefault(vid, "default" if vid == 1 else "")
    for pn, p in ports.items():
        if re.match(r"^\d+/\d+", pn):
            p["untagged"] = [1]
            p["edge_cfg"] = False
    for m in re.finditer(r"^interface\s+(\S+)\s*\n([\s\S]*?)^exit\s*$", rc, re.M):
        pn, body = m.group(1), m.group(2)
        if pn not in ports:
            continue
        p = ports[pn]
        if re.search(r"^spanning-tree edgeport\s*$", body, re.M):
            p["edge_cfg"] = True
        mem = set(p["untagged"])
        tagged = set()
        for mm in re.finditer(r"^vlan participation include\s+(\S+)", body, re.M):
            mem.update(_vlan_list(mm.group(1)))
        for mm in re.finditer(r"^vlan participation exclude\s+(\S+)", body, re.M):
            mem.difference_update(_vlan_list(mm.group(1)))
        for mm in re.finditer(r"^vlan tagging\s+(\S+)", body, re.M):
            tagged.update(_vlan_list(mm.group(1)))
        pv = _g(r"^vlan pvid\s+(\d+)", body)
        if pv:
            p["pvid"] = int(pv)
        # newer firmware (e.g. AN-920): switchport mode trunk / access
        mode = _g(r"^switchport mode\s+(\S+)", body)
        if mode == "trunk":
            nat = int(_g(r"^switchport trunk native vlan\s+(\d+)", body) or 1)
            al = _g(r"^switchport trunk allowed vlan\s+(?:add\s+)?(\S+)", body)
            allowed = set(vids) if (al is None or al == "all") else set(_vlan_list(al))
            mem, tagged = allowed | {nat}, allowed - {nat}
            p["pvid"] = nat
        elif mode == "access":
            av = int(_g(r"^switchport access vlan\s+(\d+)", body) or 1)
            mem, tagged = {av}, set()
            p["pvid"] = av
        p["tagged"] = sorted(v for v in mem if v in tagged)
        p["untagged"] = sorted(v for v in mem if v not in tagged)
        if re.search(r"^shutdown\s*$", body, re.M):
            p["admin_down"] = True
        if re.search(r"^spanning-tree (port mode disable|disable)", body, re.M):
            p["stp_port_enabled"] = False
    for p in ports.values():
        p["oper_edge"] = p["edge_cfg"] if p.get("link") else None
    if not stp["is_root"]:
        stp["root_port"] = next((n for n, p in ports.items() if (p.get("stp_role") or "").lower() == "root"), None)
    else:
        stp["root_port"] = None

    lr = out.get("show lldp remote-device all", "")
    cur = None
    for line in lr.splitlines():
        m = re.match(r"^(\d+/\d+(?:/\d+)?)\s+(\d+)\s+(\S+)\s+(\S+)\s*(\S*)", line)
        if m:
            cur = {"local": m.group(1), "chassis": norm_mac(m.group(3)), "caps": "",
                   "remote_port": m.group(4), "sysname": m.group(5) or "", "mgmt_ip": ""}
            d["lldp"].append(cur)
    det = out.get("show lldp remote-device detail all", "")
    for blk in re.split(r"\n(?=Local Interface:)", det):
        loc = _g(r"Local Interface:\s*(\S+)", blk)
        if not loc:
            continue
        caps = _g(r"System Capabilities Enabled:\s*(.*)$", blk) or ""
        name = _g(r"System Name:\s*(.*)$", blk) or ""
        ip = _g(r"Management Address:[\s\S]*?Address:\s*(\d+\.\d+\.\d+\.\d+)", blk) or ""
        letters = []
        for word, ch in (("bridge", "B"), ("wlan", "W"), ("router", "R"), ("station", "S"), ("telephone", "T")):
            if word in caps.lower():
                letters.append(ch)
        for n in d["lldp"]:
            if n["local"] == loc:
                n["caps"] = ",".join(letters) or n["caps"]
                n["sysname"] = n["sysname"] or name
                n["mgmt_ip"] = ip

    for line in out.get("show mac-addr-table", "").splitlines():
        m = re.match(r"^\d+\s+([0-9A-Fa-f:]{17})\s+(\d+/\d+(?:/\d+)?)\s", line.strip())
        if m:
            P(m.group(2))["macs"] += 1
            if m.group(1).lower().startswith(MOTU_OUI):
                P(m.group(2))["motu"] = True

    ig = out.get("show igmpsnooping", "")
    d["igmp"] = {"snooping": bool(re.search(r"^Admin Mode\.+\s*Enable", ig, re.M)), "vlans": {}}
    snoop_vlans = set()
    for m in re.finditer(r"^VLAN ID\.+\s*(\d+)\s*\n\s*IGMP Snooping Admin Mode\.+\s*(\w+)", ig, re.M):
        if m.group(2).lower().startswith("enable"):
            snoop_vlans.add(int(m.group(1)))
    for m in re.finditer(r"VLAN (\d+)\s*:\s*IGMP Snooping querier status([\s\S]*?)(?=VLAN \d+\s*:|\Z)",
                         out.get("show igmpsnooping querier vlans", "")):
        b = m.group(2)
        d["igmp"]["vlans"][int(m.group(1))] = {
            "snooping": d["igmp"]["snooping"] and int(m.group(1)) in snoop_vlans,
            "querier": (_g(r"Operational State\.+\s*(\S+)", b) or "").lower() == "querier",
            "querier_ip": _g(r"Querier VLAN Address\.+\s*(\S+)", b) or ""}
    for v in snoop_vlans:
        d["igmp"]["vlans"].setdefault(v, {"snooping": d["igmp"]["snooping"], "querier": False, "querier_ip": ""})
    # per-port counters (core.collect_one adds "show interface <port>" for linked ports)
    for blk in re.split(r"\n(?=Interface\s*:\.*\s*\d)", out.get("show interface ports", "")):
        pn = _g(r"Interface\s*:\.*\s*(\S+)", blk)
        if not pn or pn not in ports:
            continue
        p = ports[pn]
        for key, pat in (("rx_err", r"Packets Received With Error\.+\s*(\d+)"),
                         ("tx_err", r"Transmit Packet Errors\.+\s*(\d+)"),
                         ("link_downs", r"Number of link down events\.+\s*(\d+)"),
                         ("rx_bcast", r"Broadcast Packets Received\.+\s*(\d+)")):
            v = _g(pat, blk)
            if v is not None:
                p[key] = int(v)
        p["counters_age_s"] = _secs_from_words(_g(r"Time Since Counters Last Cleared\.+\s*(.+)$", blk))

    parse_fastpath_poe(out, d, ports)
    lg = out.get("show logging buffered", "")
    d["logs"] = parse_logs(lg, "fastpath")
    d["logs"]["severity"] = None
    d["logs"]["buffer"] = _g(r"Buffered Log Threshold \(lines\)\s*:\s*(\d+)", lg)
    _drop_lags(ports)
    return d


POE_PORT_RE = re.compile(
    r"^(\d+/\d+/\d+)\s+(?:Yes|No)\s+\d+\s+(\S+)\s+(\d+)\s+\d+\s+\d+\s+(\d+)\s+(.+?)\s{2,}(.+?)\s*$", re.M)


def parse_fastpath_poe(out, d, ports):
    """'show poe' (totals) and 'show poe port info all' (per port). Absent on non-PoE models."""
    g = out.get("show poe", "")
    used = _g(r"^Total Power Consumed\.+\s*([\d.]+)", g)
    if used is None:
        return
    d["poe"] = {"used_w": float(used),
                "available_w": float(_g(r"^Total Power Available\.+\s*([\d.]+)", g) or 0) or None,
                "threshold_w": float(_g(r"^Threshold Power\.+\s*([\d.]+)", g) or 0) or None}
    for m in POE_PORT_RE.finditer(out.get("show poe port info all", "")):
        pn = m.group(1)
        if pn in ports:
            ports[pn].update({"poe_w": int(m.group(3)) / 1000.0, "poe_class": m.group(2),
                              "poe_status": m.group(5).strip(), "poe_fault": m.group(6).strip(),
                              "poe_temp_c": int(m.group(4))})


def parse_ap(text):
    """Araknis AP menu CLI (AN-830 / AN-520 etc.): the 'stat' pages read by apcollect."""
    ap = {"model": _g(r"Device Name -- (\S+)", text), "serial": _g(r"Serial Number -- (\S+)", text),
          "mac": norm_mac(_g(r"Ethernet MAC -- (\S+)", text) or ""),
          "firmware": _g(r"Firmware Version -- (\S+)", text),
          "clock": _g(r"Current Time -- (.+?)\s*$", text), "channels": {}}
    up = _g(r"\d+:\d+:\d+\s+up\s+(.+?)\s*$", text)
    ap["uptime"] = up
    days = _g(r"(\d+)\s+day", up or "")
    hm = re.search(r"(\d+):(\d+)", up or "")
    mins = _g(r"(\d+)\s+min", up or "")
    if up:
        s = int(days or 0) * 86400 + (int(hm.group(1)) * 3600 + int(hm.group(2)) * 60 if hm else 0) + int(mins or 0) * 60
        ap["uptime_s"] = s
        ap["uptime_days_only"] = bool(days) and not hm and not mins   # CLI may give whole days only
    eth = re.search(r"^eth0\s[\s\S]*?RX packets:(\d+) errors:(\d+) dropped:(\d+)[\s\S]*?TX packets:(\d+) errors:(\d+) dropped:(\d+)", text, re.M)
    if eth:
        ap["eth"] = {"rx": int(eth.group(1)), "rx_err": int(eth.group(2)), "rx_drop": int(eth.group(3)),
                     "tx": int(eth.group(4)), "tx_err": int(eth.group(5)), "tx_drop": int(eth.group(6))}
    for band, ch in re.findall(r"===== channel(\d)[\s\S]*?Current Frequency:[\d.]+ GHz \(Channel (\d+)\)", text):
        ap["channels"][{"2": "2.4G", "5": "5G", "6": "6G"}[band]] = int(ch)
    return ap


def _drop_lags(ports):
    for k in list(ports):
        p = ports[k]
        if re.match(r"(?i)^(po|lag)", k) and not p.get("link"):
            del ports[k]


STP_LOG_RE = re.compile(r"(spanning|topology change|\bstp\b|\brstp\b|root (bridge|port)|new root|"
                        r"bpdu|dot1s)", re.I)
LOG_TS_RE = re.compile(r"(?:<\d+>\s*)?(?:(\d{4})\s+)?([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}:\d{2}:\d{2})")


def label_interface(text, pn):
    """Newer FASTPATH firmware (AN-920) leaves the 'Interface : 1/0/1' line out of
    'show interface <port>'; put it back so the parsers know which port it is."""
    if re.search(r"^\s*Interface\s*:", text, re.M):
        return text
    return f"Interface :.................................. {pn}\n" + text


def fastpath_up_ports(outputs):
    """Linked ports from 'show port status all', or 'show port all' on newer firmware."""
    up = re.findall(r"^(\d+/\d+(?:/\d+)?)\s+.*\bUp\b", outputs.get("show port status all", ""), re.M)
    if not up:
        up = re.findall(r"^(\d+/\d+(?:/\d+)?)\s+.*\sUp\s", outputs.get("show port all", ""), re.M)
    return up


def iss_bcast(text):
    """Araknis 'show interfaces ... counters': {port: InBcast}."""
    res = {}
    for m in re.finditer(r"^((?:Gi|Ex|Te)\d\S*)\s+\d+\s+\d+\s+\d+\s+\d+\s+(\d+)\s+\d+", text, re.M):
        res.setdefault(m.group(1), int(m.group(2)))     # first table = the In counters
    return res


def fastpath_bcast(text):
    """Netgear 'show interface <port>': {port: Broadcast Packets Received}."""
    res = {}
    for blk in re.split(r"\n(?=Interface\s*:\.*\s*\d)", text):
        pn = _g(r"Interface\s*:\.*\s*(\S+)", blk)
        v = _g(r"Broadcast Packets Received\.+\s*(\d+)", blk)
        if pn and v is not None:
            res[pn] = int(v)
    return res


def parse_logs(text, family):
    entries = [l for l in text.splitlines() if re.match(r"^\s*<\d+>", l)]
    stp_lines = [l for l in entries if STP_LOG_RE.search(l)]
    times = []
    link_down = {}
    year = dt.date.today().year
    for l in entries:
        m = LOG_TS_RE.search(l)
        if not m:
            continue
        try:
            t = dt.datetime.strptime(f"{m.group(1) or year} {m.group(2)} {m.group(3)} {m.group(4)}",
                                     "%Y %b %d %H:%M:%S")
            times.append(t)
        except ValueError:
            continue
        ld = re.search(r"Link Down:\s*([0-9/]+)", l)
        if ld:
            cur = link_down.setdefault(ld.group(1), {"last": None, "n": 0})
            cur["n"] += 1
            if cur["last"] is None or t.isoformat() > cur["last"]:
                cur["last"] = t.isoformat()
    return {"entries": len(entries), "stp_events": len(stp_lines),
            "stp_lines": stp_lines[:200],
            "first": min(times).isoformat() if times else None,
            "last": max(times).isoformat() if times else None,
            "link_down": link_down}


def split_raw(text):
    """Split a saved backup .txt back into {command: output}."""
    outs, cur = {}, None
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        l = lines[i]
        if l.startswith("== ") and i > 0 and lines[i - 1].startswith("=" * 20):
            cur = l[3:].strip()
            outs[cur] = []
            i += 2
            continue
        if cur is not None and not (l.startswith("=" * 20) and i + 1 < len(lines) and lines[i + 1].startswith("== ")):
            outs[cur].append(l)
        i += 1
    return {k: "\n".join(v).strip("\n") for k, v in outs.items()}


# ===================================================================== CPU
def parse_cpu(family, out):
    """{pct, window, samples, mem_pct, mem_free_kb, top: [[task, pct]]} or None.
    FASTPATH gives true 5 s / 60 s / 5 min averages. ISS (AN-320) only gives an instant
    reading, so core.collect_iss takes several and they are averaged here."""
    if family == "rtk":
        return an210.cpu(out)
    if family == "fastpath":
        o = out.get("show process cpu", "") or ""
        t = re.search(r"Total CPU Utilization\s+([\d.]+)%\s+([\d.]+)%\s+([\d.]+)%", o)
        if not t:
            return None
        r = {"pct": float(t.group(3)), "pct_5s": float(t.group(1)), "pct_60s": float(t.group(2)),
             "window": "5-minute average", "samples": 1}
        top = []
        for m in re.finditer(r"^\s*\d+\s+(\S+)\s+[\d.]+%\s+[\d.]+%\s+([\d.]+)%", o, re.M):
            top.append([m.group(1).strip("()"), float(m.group(2))])
        r["top"] = sorted(top, key=lambda x: -x[1])[:3]
        fr = re.search(r"^free\s+(\d+)", o, re.M)
        al = re.search(r"^alloc\s+(\d+)", o, re.M)
        if fr and al:
            r["mem_free_kb"] = int(fr.group(1))
            r["mem_pct"] = round(100 * int(al.group(1)) / (int(al.group(1)) + int(fr.group(1))), 1)
        return r
    if family == "iss":
        busy, mem = [], None
        for k in sorted(out):
            if not k.startswith("show system utilization"):
                continue
            o = out[k] or ""
            i = re.search(r"^idle\s*:\s*([\d.]+)", o, re.M)
            if i:
                busy.append(round(100 - float(i.group(1)), 1))
            tot = re.search(r"^total\s*:\s*(\d+)", o, re.M)
            fr = re.search(r"^free\s*:\s*(\d+)", o, re.M)
            us = re.search(r"^used\s*:\s*(\d+)", o, re.M)
            if tot and us:
                mem = (int(tot.group(1)), int(us.group(1)), int(fr.group(1)) if fr else None)
        if not busy:
            return None
        r = {"pct": round(sum(busy) / len(busy), 1), "max": max(busy), "readings": busy,
             "window": f"average of {len(busy)} instant reading{'s' if len(busy) != 1 else ''}",
             "samples": len(busy)}
        if mem:
            r["mem_pct"] = round(100 * mem[1] / mem[0], 1)
            r["mem_free_kb"] = mem[2]
        return r
    return None


def parse(family, out):
    try:
        if family in ("iss", "fastpath", "rtk"):
            d = an210.parse(out) if family == "rtk" else parse_iss(out) if family == "iss" else parse_fastpath(out)
            try:
                d["cpu"] = parse_cpu(family, out)
            except Exception:
                d["cpu"] = None
            return d
    except Exception as e:  # never let one odd output kill a run
        return {"family": family, "ports": {}, "vlans": {}, "lldp": [], "stp": {}, "logs": {},
                "notes": [f"Could not read this switch's output ({e}). The raw backup file is still saved."],
                "model": "?", "firmware": "?", "mac": ""}
    return {"family": family, "ports": {}, "vlans": {}, "lldp": [], "stp": {}, "logs": {},
            "notes": ["Unknown switch type."], "model": "?", "firmware": "?", "mac": ""}
