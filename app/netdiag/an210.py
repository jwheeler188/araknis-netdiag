"""Araknis AN-210 / AN-310 (firmware 1.3.x): ports are gi1, gi2 ... READ-ONLY support.

These use a different command set from the AN-220 / 320 / 420, so they have their own
family, "rtk". Written from real output of two switches on v1.3.10.55. The tool never
sends configuration changes to this family (see actions.py)."""
import re
import time

NO_CHANGES = ("NetDiag can read AN-210 / AN-310 switches but not change them. "
              "Make this change in the switch's web page")
COMMANDS = ["show version", "show info", "show clock", "show spanning-tree", "show vlan",
            "show lldp neighbor", "show mac address-table", "show ip igmp snooping",
            "show ip igmp snooping querier", "show storm-control", "show poe",
            "show cpu utilization", "show memory statistics"]
CPU_CMD = "show cpu utilization"
PORT = r"(?:gi|te|xg|fa)\d+"
ROLES = {"root": "Root", "desg": "Designated", "designated": "Designated", "altn": "Alternate",
         "alternate": "Alternate", "back": "Backup", "backup": "Backup", "dsbl": "Disabled", "disabled": "Disabled"}
STATES = {"frw": "Forwarding", "forwarding": "Forwarding", "blk": "Blocking", "blocking": "Blocking",
          "dsc": "Discarding", "discarding": "Discarding", "lrn": "Learning", "learning": "Learning",
          "lsn": "Listening", "listening": "Listening", "dsbl": "Disabled", "disabled": "Disabled"}


def is_rtk(text):
    """True if this 'show spanning-tree' output came from an AN-210 / AN-310."""
    return bool(re.search(r"Number of topology changes\s+\d+\s+last change occurred", text or "", re.I)
                or re.search(r"Prio\.Nbr\s+Cost\s+Sts\s+Role\s+EdgePort", text or "", re.I))


def _i(pat, text):
    m = re.search(pat, text or "", re.M | re.I)
    return int(m.group(1)) if m else None


def _s(pat, text):
    m = re.search(pat, text or "", re.M | re.I)
    return m.group(1).strip() if m else None


def hms(s):
    """'4227:48:14' (hours:minutes:seconds) -> seconds."""
    m = re.match(r"^(\d+):(\d+):(\d+)$", s or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


def expand(text):
    """'gi1-26,lag1-8' -> [gi1, ..., gi26, lag1, ...]"""
    out = []
    for tok in re.split(r"[,\s]+", (text or "").strip()):
        m = re.match(r"^([a-z]+)(\d+)-(?:[a-z]+)?(\d+)$", tok, re.I)
        if m:
            out += [f"{m.group(1)}{n}" for n in range(int(m.group(2)), int(m.group(3)) + 1)]
        elif re.match(r"^[a-z]+\d+$", tok, re.I):
            out.append(tok)
    return out


def split_ports(text, header):
    """Text gathered port by port, each part labelled '#PORT gi1' -> {port: text}."""
    out = {}
    for blk in (text or "").split(f"#{header} ")[1:]:
        pn, _, body = blk.partition("\n")
        out[pn.strip()] = body
    return out


def stp(text):
    from .parsers import norm_mac
    d = {"enabled": not re.search(r"spanning[- ]tree\s+(?:is\s+)?disabled", text or "", re.I)}
    m = re.search(r"enabled mode\s+(\S+)", text or "", re.I)
    d["mode"] = m.group(1).lower() if m else ""
    m = re.search(r"Root ID\s+Priority\s+(\d+)\s*\n\s*Address\s+(\S+)", text or "", re.I)
    if m:
        d["root_prio"], d["root_mac"] = int(m.group(1)), norm_mac(m.group(2))
    m = re.search(r"Bridge ID\s+Priority\s+(\d+)\s*\n\s*Address\s+(\S+)", text or "", re.I)
    if m:
        d["bridge_prio"], d["bridge_mac"] = int(m.group(1)), norm_mac(m.group(2))
    head = re.split(r"Bridge ID", text or "", flags=re.I)[0]
    d["is_root"] = bool(re.search(r"is the root", text or "", re.I)
                        or (d.get("root_mac") and d.get("root_mac") == d.get("bridge_mac")))
    d["root_port"] = None if d["is_root"] else _s(r"^\s*Port\s+(" + PORT + r"|lag\d+)", head)
    m = re.search(r"Number of topology changes\s+(\d+)(?:\s+last change occurred\s+(\S+))?", text or "", re.I)
    d["tc_count"] = int(m.group(1)) if m else None
    d["tc_since_s"] = hms(m.group(2)) if m else None
    d["hello"] = _s(r"Hello Time\s+(\d+)", text)
    d["max_age"] = _s(r"Max Age\s+(\d+)", text)
    d["fwd_delay"] = _s(r"Forward Delay\s+(\d+)", text)
    d["bpduguard_global"] = None
    return d


def rx_broadcasts(text):
    return _i(r"^\s*Received (\d+) broadcasts", text)


def cpu(out):
    busy = [float(v) for k in sorted(out) if k.startswith(CPU_CMD)
            for v in re.findall(r"^\s*Current:\s*([\d.]+)\s*%", out[k] or "", re.M)]
    if not busy:
        return None
    r = {"pct": round(sum(busy) / len(busy), 1), "max": max(busy), "readings": busy, "samples": len(busy),
         "window": f"average of {len(busy)} instant reading{'s' if len(busy) != 1 else ''}"}
    m = re.search(r"^Mem:\s+(\d+)\s+(\d+)\s+(\d+)", out.get("show memory statistics", "") or "", re.M)
    if m:
        r["mem_pct"] = round(100 * int(m.group(2)) / int(m.group(1)), 1)
        r["mem_free_kb"] = int(m.group(3))
    return r


def poll(cli):
    """One monitor-mode reading."""
    d = stp(cli.run("show spanning-tree", timeout=40))
    return {"root": d.get("root_mac"), "root_prio": d.get("root_prio"), "tc": d.get("tc_count"),
            "since": d.get("tc_since_s"), "root_port": "(is root)" if d["is_root"] else (d.get("root_port") or "?")}


def _speed(speed, duplex):
    m = re.search(r"(\d+)\s*([MG])", speed or "", re.I)
    if not m:
        return ""
    n, u = int(m.group(1)), m.group(2).upper()
    s = f"{n // 1000}Gbps" if u == "M" and n >= 1000 and n % 1000 == 0 else f"{n}{u}bps"
    return s + (" half" if "half" in (duplex or "").lower() else "")


def _status(text):
    """The one-line 'show interfaces gi1 status' table. Read from the right-hand end, because
    names can contain spaces and a long name pushes the other columns along."""
    lines = (text or "").splitlines()
    for i, h in enumerate(lines[:-1]):
        if re.match(r"\s*Port\s+Name\s+Status", h):
            m = re.match(r"\s*\S+\s+(.*?)\s*((?:not\s?)?connect\w*|\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$", lines[i + 1])
            if m:
                return {"desc": m.group(1).strip(), "status": m.group(2), "duplex": m.group(4), "speed": m.group(5)}
    return None


def collect(r, outputs, progress=None, name=""):
    """Read each port. r.run() is a live switch or a saved backup being re-read."""
    names = re.findall(r"^\s*(" + PORT + r")\s+(?:enable|disable)", outputs.get("show storm-control", ""), re.M)
    if not names:
        names = [p for p in expand(" ".join(re.findall(r"\|([^|\n]*\d[^|\n]*)", outputs.get("show vlan", ""))))
                 if re.match(PORT + "$", p)]
    names = list(dict.fromkeys(names))
    got = {k: [] for k in ("status", "counters", "switchport", "stp", "lldp")}
    nb = set(re.findall(r"^\s*(" + PORT + r")\s*\|", outputs.get("show lldp neighbor", ""), re.M))
    for i, pn in enumerate(names, 1):
        if progress:
            progress(name, i, len(names), f"port {pn}")

        def ask(kind, cmd):
            o = r.run(cmd, timeout=30)
            got[kind].append(f"#PORT {pn}\n{o}")
            return o
        st = _status(ask("status", f"show interfaces {pn} status")) or {}
        ask("switchport", f"show interfaces switchport {pn}")
        if st.get("status", "").lower().startswith("connected"):
            ask("counters", f"show interfaces {pn}")
            ask("stp", f"show spanning-tree interfaces {pn}")
        if pn in nb:
            ask("lldp", f"show lldp interfaces {pn} neighbor")
    for k, v in got.items():
        outputs[f"rtk {k}"] = "\n".join(v)
    for i in (2, 3):                     # instant readings only, so take a few
        if hasattr(r, "cli"):
            time.sleep(3)
        outputs[f"{CPU_CMD} ({i})"] = r.run(CPU_CMD, timeout=30)


def _caps(text):
    out = []
    for word, letter in (("bridge", "B"), ("router", "R"), ("wlan", "W"), ("access point", "W"),
                         ("telephone", "T"), ("station", "S")):
        if word in (text or "").lower() and letter not in out:
            out.append(letter)
    return ",".join(out)


def parse(out):
    from .parsers import blank_port, norm_mac, _secs_from_words, _drop_lags, MOTU_OUI
    info = out.get("show info", "")
    d = {"family": "rtk", "ports": {}, "vlans": {}, "lldp": [], "notes": [], "stp": stp(out.get("show spanning-tree", "")),
         "logs": {"entries": 0, "stp_events": 0, "stp_lines": [], "first": None, "last": None, "link_down": {},
                  "severity": "not read", "buffer": None},
         "model": "Araknis AN-210/310",
         "firmware": _s(r"^Firmware Version\s*:\s*(\S+)", info) or _s(r"^Firmware Version\s*:\s*(\S+)", out.get("show version", "")),
         "mac": norm_mac(_s(r"^MAC Address\s*:\s*(\S+)", info) or ""),
         "serial": _s(r"^Serial Nums?\s*:\s*(\S+)", info),
         "uptime_s": _secs_from_words(_s(r"^System Uptime\s*:\s*(.+)$", info)),
         "clock": (out.get("show clock", "") or "").strip()}
    d["notes"].append("AN-210 / AN-310: read-only in NetDiag. This switch's event log and its configured (as opposed to "
                      "current) edge-port setting are not read.")
    ports = d["ports"]

    def P(n):
        return ports.setdefault(n, blank_port())

    for m in re.finditer(r"^\s*(" + PORT + r"|lag\d+)\s+(?:enabled|disabled)\s+(\d+)\.\d+\s+\d+\s+(\S+)\s+(\S+)",
                         out.get("show spanning-tree", ""), re.M | re.I):
        p = P(m.group(1))
        p["stp_port_prio"] = int(m.group(2))
        p["stp_state"] = STATES.get(m.group(3).lower(), m.group(3))
        p["stp_role"] = ROLES.get(m.group(4).lower(), m.group(4))
    for pn, t in split_ports(out.get("rtk stp"), "PORT").items():
        p = P(pn)
        st, role = _s(r"State:\s*(\w+)", t), _s(r"Role:\s*(\w+)", t)
        p["stp_state"] = STATES.get((st or "").lower(), st) or p["stp_state"]
        p["stp_role"] = ROLES.get((role or "").lower(), role) or p["stp_role"]
        e = _s(r"Edge Port:\s*(\w+)", t)
        p["oper_edge"] = e.lower() == "yes" if e else None
        p["bpdu_rx"] = _i(r"BPDU:\s*sent\s+\d+\s*,\s*received\s+(\d+)", t)
    for pn, t in split_ports(out.get("rtk status"), "PORT").items():
        p, s = P(pn), _status(t)
        if s:
            p["link"] = s["status"].lower().startswith("connected")
            p["status"], p["desc"] = s["status"], s["desc"]
            p["speed"] = _speed(s["speed"], s["duplex"]) if p["link"] else ""
    for pn, t in split_ports(out.get("rtk counters"), "PORT").items():
        p = P(pn)
        p["rx_err"], p["tx_err"] = _i(r"^\s*(\d+) input errors", t), _i(r"^\s*(\d+) output errors", t)
        p["rx_bcast"] = rx_broadcasts(t)
    for pn, t in split_ports(out.get("rtk switchport"), "PORT").items():
        p = P(pn)
        p["pvid"] = _i(r"^PVID\s*:\s*(\d+)", t)
        p["frame_type"] = _s(r"^Acceptable Frame Type\s*:\s*(.+)$", t) or ""
        p["port_mode"] = _s(r"^Port Mode\s*:\s*(.+)$", t)

    vid = None
    for line in out.get("show vlan", "").splitlines():
        c = [x.strip() for x in line.split("|")]
        if len(c) < 4 or not (c[0].isdigit() or c[0] == ""):
            continue
        if c[0].isdigit():
            vid = int(c[0])
            d["vlans"][vid] = c[1]
        if vid is None:
            continue
        for col, key in ((2, "untagged"), (3, "tagged")):
            for pn in expand(c[col]):
                if pn.lower().startswith("lag") and pn not in ports:
                    continue
                if vid not in P(pn)[key]:
                    P(pn)[key].append(vid)

    detail = split_ports(out.get("rtk lldp"), "PORT")
    for line in out.get("show lldp neighbor", "").splitlines():
        c = [x.strip() for x in line.split("|")]
        if len(c) < 6 or not re.match(PORT + "$", c[0]):
            continue
        n = {"local": c[0], "chassis": norm_mac(c[1]), "remote_port": c[2], "sysname": c[3], "caps": _caps(c[4]), "mgmt_ip": ""}
        for blk in re.split(r"(?=^Device ID:)", detail.get(c[0], ""), flags=re.M):
            if norm_mac(_s(r"^Device ID:\s*(\S+)", blk) or "") == n["chassis"]:
                n["sysname"] = _s(r"^System Name:[ \t]*(.+)$", blk) or n["sysname"]
                n["mgmt_ip"] = _s(r"^Management address:\s*(\d+\.\d+\.\d+\.\d+)", blk) or ""
        d["lldp"].append(n)

    for m in re.finditer(r"^\s*\d+\s*\|\s*([0-9A-F:]{17})\s*\|[^|]*\|\s*(" + PORT + r"|lag\d+)\s*$",
                         out.get("show mac address-table", ""), re.M | re.I):
        P(m.group(2))["macs"] += 1
        if m.group(1).lower().startswith(MOTU_OUI):
            P(m.group(2))["motu"] = True

    on = bool(re.search(r"^\s*Snooping\s*:\s*Enabled", out.get("show ip igmp snooping", ""), re.M | re.I))
    d["igmp"] = {"snooping": on, "vlans": {}}
    for line in out.get("show ip igmp snooping querier", "").splitlines():
        c = [x.strip() for x in line.split("|")]
        if len(c) >= 5 and c[0].isdigit():
            d["igmp"]["vlans"][int(c[0])] = {"snooping": on, "querier": c[2].lower() == "querier",
                                             "querier_ip": c[4] if re.match(r"\d+\.", c[4]) else ""}

    poe = out.get("show poe", "")
    used, budget = _s(r"^Allocated Power\s*:\s*([\d.]+)", poe), _s(r"^PowerBudget\s*:\s*([\d.]+)", poe)
    if used is not None:
        d["poe"] = {"used_w": float(used), "available_w": float(budget) if budget else None, "threshold_w": None}
        for m in re.finditer(r"^\s*(" + PORT + r")\s+\S+\s+\S+\s+\S+\s+Delivering\s+[\d.]+\s+\d+\s+([\d.]+)\s+(\S+)", poe, re.M):
            P(m.group(1)).update({"poe_w": float(m.group(2)), "poe_class": m.group(3), "poe_status": "Delivering"})
    _drop_lags(ports)
    return d
