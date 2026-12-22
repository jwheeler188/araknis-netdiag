"""The ONLY module that changes switch configuration.

Everything goes through an approved plan (plans/approved_plan.json):
  {"created": ..., "approved_by": ..., "based_on_backup": stamp,
   "items": [{"id": "A01", "op": ..., "switch": ..., "port": ..., "vlan": ..., "value": ...,
              "why": text, "finding": "F03", "status": "approved|applied|failed|removed",
              "result": text}]}

Safety rules enforced here (not just in the menus):
  * nothing is sent without a fresh connection, a fresh LLDP check, a backup of
    the switch's current state, and the user typing CONFIRM
  * ports that link to another switch can't be made edge, bounced, have their
    native VLAN changed or be removed from a VLAN
  * VLAN changes only for VLANs that already exist on that switch
  * spanning-tree priority must be a multiple of 4096 between 0 and 61440
  * the running config is only saved to startup after the user checks the result
"""
import datetime as dt
import os
import re

from . import parsers
from .analysis import describe
from .core import load_json, save_json, stamp, safe_name
from .transport import ERROR_RE

UPLINK_BLOCKED = {"edge_on", "bounce", "pvid", "vlan_remove", "vlan_add_untagged"}
UNVERIFIED = {"vlan_add_untagged"}   # syntax not yet proven on real Araknis hardware


def plan_path(site):
    return site.path("plans", "approved_plan.json")


def load_plan(site):
    return load_json(plan_path(site), None)


def save_plan(site, plan):
    save_json(plan_path(site), plan)
    save_json(site.path("plans", f"plan_{stamp()}.json"), plan)  # history copy


def new_plan(site, items, approved_by, backup_stamp):
    plan = load_plan(site) or {"items": []}
    existing = [i for i in plan.get("items", []) if i.get("status") == "approved"]
    n = len(plan.get("items", []))
    for it in items:
        dup = any(e["op"] == it["op"] and e["switch"] == it["switch"] and e.get("port") == it.get("port")
                  and e.get("vlan") == it.get("vlan") and e.get("value") == it.get("value") for e in existing)
        if dup:
            continue
        n += 1
        it = dict(it, id=f"A{n:02d}", status="approved")
        plan["items"].append(it)
        existing.append(it)
    plan.update({"updated": dt.datetime.now().isoformat(timespec="seconds"),
                 "approved_by": approved_by, "based_on_backup": backup_stamp})
    save_plan(site, plan)
    return plan


# ------------------------------------------------------------ command builders
def iss_if(port):
    m = re.match(r"(?i)^(te|gi|ex|fa)?\s*(\d+/\d+)$", port.strip())
    if not m:
        return f"gigabitethernet {port}"
    t = {"te": "tengigabitethernet", "ex": "extreme-ethernet", "fa": "fastethernet"}.get((m.group(1) or "").lower(),
                                                                                        "gigabitethernet")
    return f"{t} {m.group(2)}"


def commands_for(family, items):
    """Return (config lines, save command) for the items on one switch."""
    if family == "rtk":
        raise ValueError(parsers.an210.NO_CHANGES)
    L = []
    if family == "iss":
        L.append("configure terminal")
        for it in items:
            op, p = it["op"], it.get("port")
            if op == "edge_on":
                L += [f"interface {iss_if(p)}", "spanning-tree portfast", "exit"]
            elif op == "edge_off":
                L += [f"interface {iss_if(p)}", "no spanning-tree portfast", "exit"]
            elif op == "switch_link":
                L += [f"interface {iss_if(p)}", "no spanning-tree portfast", "no spanning-tree auto-edge", "exit"]
            elif op == "frame_all":
                L += [f"interface {iss_if(p)}", "switchport acceptable-frame-type all", "exit"]
            elif op == "pvid":
                L += [f"interface {iss_if(p)}", f"switchport pvid {int(it['value'])}", "exit"]
            elif op == "vlan_add_tagged":
                L += [f"vlan {int(it['vlan'])}", f"ports add {iss_if(p)}", "exit"]
            elif op == "vlan_add_untagged":
                L += [f"vlan {int(it['vlan'])}", f"ports add {iss_if(p)} untagged {iss_if(p)}", "exit"]
            elif op == "vlan_remove":
                L += [f"vlan {int(it['vlan'])}", f"no ports {iss_if(p)}", "exit"]
            elif op == "stp_priority":
                L += [f"spanning-tree priority {int(it['value'])}"]
            elif op == "port_priority":
                L += [f"interface {iss_if(p)}", f"spanning-tree port-priority {int(it['value'])}", "exit"]
            elif op == "bounce":
                L += [f"interface {iss_if(p)}", "shutdown", "no shutdown", "exit"]
            elif op == "bpduguard_on":
                pass  # not available on this platform
        L.append("end")
        return L, "save"
    # FASTPATH (Netgear M4xxx, Araknis AN-9xx)
    L.append("configure")
    for it in items:
        op, p = it["op"], it.get("port")
        if op == "bpduguard_on":
            L.append("spanning-tree bpduguard")
        elif op == "stp_priority":
            L.append(f"spanning-tree mst priority 0 {int(it['value'])}")
        elif op == "port_priority":
            L += [f"interface {p}", f"spanning-tree port-priority {int(it['value'])}", "exit"]
        else:
            body = {
                "edge_on": ["spanning-tree edgeport"],
                "edge_off": ["no spanning-tree edgeport"],
                "switch_link": ["no spanning-tree edgeport", "no spanning-tree auto-edge"],
                "frame_all": ["vlan acceptframe all"],
                "pvid": [f"vlan pvid {int(it.get('value') or 0)}"],
                "vlan_add_tagged": [f"vlan participation include {it.get('vlan')}", f"vlan tagging {it.get('vlan')}"],
                "vlan_add_untagged": [f"vlan participation include {it.get('vlan')}", f"no vlan tagging {it.get('vlan')}"],
                "vlan_remove": [f"vlan participation exclude {it.get('vlan')}"],
                "bounce": ["shutdown", "no shutdown"],
            }[op]
            L += [f"interface {p}"] + body + ["exit"]
    L.append("exit")
    return L, "write memory"


# ------------------------------------------------------------------ checks
def check_item(item, parsed, uplinks):
    """Return a reason this item must NOT be applied, or None if it's OK."""
    op, port = item["op"], item.get("port")
    if parsed is None:
        return "no backup of this switch to check against - run a backup first"
    if parsed.get("family") == "rtk":
        return parsers.an210.NO_CHANGES
    if port:
        if port not in parsed.get("ports", {}):
            return f"port {port} doesn't exist on this switch"
        if op in UPLINK_BLOCKED and port in uplinks:
            peer = uplinks[port]
            return (f"{port} links to another switch ({peer[0]} {peer[1]}). Changing it could cut off "
                    f"everything behind it, so it's blocked")
    if op in ("vlan_add_tagged", "vlan_add_untagged", "vlan_remove"):
        v = int(item.get("vlan") or 0)
        vl = {int(k) for k in parsed.get("vlans", {})}
        if v not in vl:
            return f"VLAN {v} doesn't exist on this switch. Create it in the switch's web page first"
        if op == "vlan_remove" and v == 1:
            return "removing a port from VLAN 1 is blocked (management VLAN on most installs)"
    if op == "pvid":
        v = int(item.get("value") or 0)
        if v not in {int(k) for k in parsed.get("vlans", {})}:
            return f"VLAN {v} doesn't exist on this switch"
    if op == "port_priority":
        v = int(item.get("value", -1))
        if v < 0 or v > 240 or v % 16:
            return "port priority must be a multiple of 16 between 0 and 240"
    if op == "stp_priority":
        v = int(item.get("value", -1))
        if v < 0 or v > 61440 or v % 4096:
            return "priority must be a multiple of 4096 between 0 and 61440"
    if op == "bpduguard_on" and parsed.get("family") == "iss":
        return "Araknis AN-2xx/3xx/4xx switches don't have BPDU Guard"
    return None


def live_uplinks(cli, family, site_names_by_mac):
    """Ask the switch right now which ports have another switch on them (LLDP)."""
    if family == "iss":
        txt = cli.run("show lldp neighbors", timeout=30)
        rows = re.findall(r"^([0-9a-fA-F:.-]{12,})\s+(\S+)\s+\d+\s+(\S*)\s+(\S+)\s*$", txt, re.M)
        out = {}
        for chassis, local, caps, rport in rows:
            peer = site_names_by_mac.get(parsers.norm_mac(chassis))
            if peer or ("B" in caps.upper() and "W" not in caps.upper()):
                out[local] = (peer or "an unlisted switch", rport)
        st = cli.run("show spanning-tree", timeout=40)
        m = re.search(r"Root I[dD][\s\S]*?\n\s*Port\s+(\S+)", st)
        if m and m.group(1) not in out:
            out[m.group(1)] = ("the root switch (root port)", "")
        return out
    txt = cli.run("show lldp remote-device all", timeout=30)
    out = {}
    for local, chassis, rport in re.findall(r"^(\d+/\d+(?:/\d+)?)\s+\d+\s+(\S+)\s+(\S+)", txt, re.M):
        peer = site_names_by_mac.get(parsers.norm_mac(chassis))
        if peer:
            out[local] = (peer, rport)
    st = cli.run("show spanning-tree mst port summary 0 all", timeout=30)
    m = re.search(r"^(\d+/\d+(?:/\d+)?)\s+Enabled\s+(?:\S+\s+)?\S+\s+Root\b", st, re.M)
    if m and m.group(1) not in out:
        out[m.group(1)] = ("the root switch (root port)", "")
    return out


class _Rec:
    """Minimal runner for before/after readings (same reads as a backup)."""

    def __init__(self, cli):
        self.cli, self.raw = cli, []

    def run(self, c, stop=None, timeout=30):
        o = self.cli.run(c, timeout=timeout, stop=re.compile(stop) if stop else None)
        self.raw += ["=" * 70, "== " + c, "=" * 70, o, ""]
        return o


def read_state(cli, fam):
    """Read a switch the same way a backup does. Returns (outputs, raw text)."""
    from .core import collect_iss
    r = _Rec(cli)
    outs = {c: r.run(c, timeout=60) for c in parsers.COMMANDS[fam]}
    if fam == "iss":
        collect_iss(r, outs)
    return outs, "\n".join(r.raw)


def apply_switch(site, sw, items, parsed, by_mac, ui):
    """Apply the approved items for one switch. ui is the menu helper object
    (ask/confirm/print). Returns a list of (item, status, message)."""
    results = []
    folder = site.path("changes", f"{stamp()}_{safe_name(sw['name'])}")
    os.makedirs(folder, exist_ok=True)
    transcript = []
    ui.info(f"Connecting to {sw['name']} ({sw['ip']}) ...")
    try:
        cli = site.connect(sw, transcript=transcript)
    except Exception as e:
        ui.error(f"Could not connect: {e}")
        return [(it, "failed", f"could not connect: {e}") for it in items]
    try:
        fam = parsed.get("family") if parsed else None
        if not fam:
            from .core import detect
            fam = detect(cli)
        # ask the switch itself too, in case it was saved as the wrong type
        if fam == "rtk" or parsers.an210.is_rtk(cli.run("show spanning-tree", timeout=40)):
            ui.warn("  " + parsers.an210.NO_CHANGES + ". Nothing was sent.")
            return [(it, "blocked", parsers.an210.NO_CHANGES) for it in items]
        ui.info("Checking which ports link to other switches right now (LLDP) ...")
        ups = live_uplinks(cli, fam, by_mac)
        ok_items = []
        for it in items:
            why = check_item(it, parsed, ups)
            if why:
                ui.warn(f"  [{it['id']}] skipped: {why}")
                results.append((it, "blocked", why))
            else:
                ok_items.append(it)
        if not ok_items:
            return results
        lines, save_cmd = commands_for(fam, ok_items)
        ui.header(f"About to change {sw['name']} ({sw['ip']})")
        for it in ok_items:
            ui.say(f"  [{it['id']}] {describe(it)}")
            if it["op"] in UNVERIFIED:
                ui.warn("        This command's syntax hasn't been proven on Araknis hardware yet. "
                        "If the switch rejects it, make this change in the web page.")
            if it["op"] == "bounce":
                ui.warn(f"        Port {it['port']} will drop its link for a moment. If the device "
                        "is powered by the switch (PoE) it will REBOOT.")
            if fam == "iss" and it["op"] == "edge_on":
                ui.note("        Araknis only applies this after the port's link drops and comes back.")
        ui.say("")
        ui.say("Exact commands that will be sent:")
        for l in lines:
            ui.say("    " + l)
        ui.say(f"    (then, only if you say so: {save_cmd})")
        ui.say("")
        if not ui.confirm_word("CONFIRM", f"Type CONFIRM to send these commands to {sw['name']}"):
            ui.info("Nothing was sent.")
            return results + [(it, "approved", "not sent (cancelled)") for it in ok_items]

        ui.info("Saving the switch's current state first ...")
        _, before = read_state(cli, fam)
        with open(os.path.join(folder, "before.txt"), "w") as f:
            f.write(before)

        ui.info("Sending ...")
        errors = []
        sent_log = []
        for l in lines:
            o = cli.run(l, timeout=30)
            sent_log.append(f"> {l}\n{o}")
            if ERROR_RE.search(o or ""):
                errors.append((l, o.strip()))
                ui.error(f"  switch said: {l!r} -> {o.strip()[:200]}")
        with open(os.path.join(folder, "commands_sent.txt"), "w") as f:
            f.write("\n".join(sent_log))
        if errors:
            # make sure we're back at the top level
            cli.run("end" if fam == "iss" else "exit", timeout=10)

        ui.info("Reading the result back ...")
        outs, after = read_state(cli, fam)
        with open(os.path.join(folder, "after.txt"), "w") as f:
            f.write(after)
        newp = parsers.parse(fam, outs)
        for it in ok_items:
            ok, msg = verify(it, newp)
            results.append((it, "applied" if ok else "check", msg))
            (ui.ok if ok else ui.warn)(f"  [{it['id']}] {msg}")

        ui.say("")
        if errors:
            ui.warn("The switch rejected some commands (see above). The changes it accepted are "
                    "active but NOT saved, so a reboot would undo them.")
        ui.say("The changes are live now but not saved. If the switch reboots before you save, "
               "they're lost (which is also your undo).")
        if ui.yes(f"Save the configuration on {sw['name']} now ({save_cmd})?", default=False):
            o = cli.run(save_cmd, timeout=90, answer_confirm="y")
            with open(os.path.join(folder, "save.txt"), "w") as f:
                f.write(o)
            if ERROR_RE.search(o or "") and not re.search(r"success|saved|completed|copied", o, re.I):
                ui.error(f"Save may have failed: {o.strip()[:200]}")
            else:
                ui.ok("Saved.")
            for i, (it, st, msg) in enumerate(results):
                if st == "applied":
                    it["saved"] = True
        else:
            ui.note("Not saved. Use Actions > 'Save configuration on a switch' when you're happy.")
        return results
    finally:
        try:
            cli.close()
        except Exception:
            pass
        with open(os.path.join(folder, "session-log.txt"), "w") as f:
            f.write("".join(transcript))
        ui.note(f"Before/after copies and the full session are in: {folder}")


def verify(it, p):
    port = p.get("ports", {}).get(it.get("port") or "", {})
    op = it["op"]
    if op in ("edge_on", "edge_off", "switch_link") and port.get("edge_cfg") is None and p.get("family") == "iss":
        return True, (f"{it['port']}: command accepted. Araknis doesn't report the edge setting of a port "
                      "with no link, so it can't be confirmed until something is plugged in")
    if op == "edge_on":
        if port.get("edge_cfg"):
            if p.get("family") == "iss" and port.get("link") and not port.get("oper_edge"):
                return True, f"{it['port']} is now set to PortFast (takes effect after its link bounces)"
            return True, f"{it['port']} is now an edge port"
        return False, f"{it['port']} still doesn't show as edge - check it in the web page"
    if op == "edge_off":
        return (not port.get("edge_cfg")), f"{it['port']} edge setting " + ("removed" if not port.get("edge_cfg") else "is STILL on")
    if op == "switch_link":
        left = [t for t, k in (("edge", "edge_cfg"), ("auto-edge", "auto_edge")) if port.get(k)]
        if left:
            return False, f"{it['port']} {' and '.join(left)} still on"
        if port.get("auto_edge") is None:
            return True, f"{it['port']} edge is off; the switch doesn't report auto-edge for it, so check that in the web page"
        return True, f"{it['port']} edge and auto-edge are both off"
    if op == "frame_all":
        ok = "all" in (port.get("frame_type") or "").lower()
        return ok, f"{it['port']} frame type is now \"{port.get('frame_type')}\""
    if op == "pvid":
        return port.get("pvid") == int(it["value"]), f"{it['port']} PVID is now {port.get('pvid')}"
    if op == "vlan_add_tagged":
        ok = int(it["vlan"]) in port.get("tagged", [])
        return ok, f"{it['port']} tagged VLANs now {port.get('tagged')}"
    if op == "vlan_add_untagged":
        ok = int(it["vlan"]) in port.get("untagged", [])
        return ok, f"{it['port']} untagged VLANs now {port.get('untagged')}"
    if op == "vlan_remove":
        v = int(it["vlan"])
        ok = v not in port.get("tagged", []) and v not in port.get("untagged", [])
        return ok, f"{it['port']} VLANs now untagged {port.get('untagged')} tagged {port.get('tagged')}"
    if op == "stp_priority":
        bp = p.get("stp", {}).get("bridge_prio")
        return bp == int(it["value"]), f"bridge priority is now {bp}"
    if op == "bpduguard_on":
        g = p.get("stp", {}).get("bpduguard_global")
        return bool(g), "BPDU Guard is " + ("on" if g else "still off")
    if op == "port_priority":
        pp = port.get("stp_port_prio")
        if pp is None:
            return True, (f"{it['port']}: command accepted. The switch only reports port priority for ports "
                          "with a link, so it can't be read back until something is plugged in")
        return pp == int(it["value"]), f"{it['port']} port priority is now {pp}"
    if op == "bounce":
        return bool(port.get("link")), f"{it['port']} link is " + ("up" if port.get("link") else "DOWN - check the device")
    return True, "done"
