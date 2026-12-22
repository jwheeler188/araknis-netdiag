"""Menus. Start here: main()."""
import datetime as dt
import ipaddress
import os
import re
import sys
import threading

from . import __version__, analysis, actions, core, diagram, monitor, storm, vpn
from .parsers import port_key
from .ui import UI, table, strip_ansi

ui = UI()
TAGLINE = f"Araknis Network Diagnostic  ·  v{__version__} beta"

# Shown on the screens that are still being perfected (see README: "Beta").
BETA_NOTE = ("Beta " + __version__ + ": the analysis and the apply-plan screens are still being perfected.\n"
             "Check each finding and every command yourself before you apply anything.")


# ===================================================================== start-up
def pick_working_folder():
    home = core.get_home()
    cur = home.get("work")
    default = cur or os.path.join(os.path.expanduser("~"), "Documents", "Araknis-NetDiag")
    if cur and os.path.isdir(cur):
        k = ui.menu("Araknis Network Diagnostic  v" + __version__,
                    [("1", f"Use this working folder:  {cur}"),
                     ("2", "Choose a different folder (or create a new one)"),
                     ("q", "Quit")],
                    sub="The working folder holds every site's backups, reports and plans.", banner=TAGLINE)
        if k == "q":
            sys.exit(0)
        if k == "1":
            return cur
    else:
        ui.clear()
        ui.banner(TAGLINE)
        ui.header("Araknis Network Diagnostic  v" + __version__, "First run: choose a working folder")
        ui.say("Everything this tool saves (backups, reports, diagrams, change records) goes into one")
        ui.say("folder. Press Enter to use the suggested one, or type a different path.")
        ui.say("")
    while True:
        p = os.path.expanduser(ui.ask("Working folder", default))
        try:
            os.makedirs(os.path.join(p, "sites"), exist_ok=True)
            test = os.path.join(p, ".write-test")
            open(test, "w").close()
            os.remove(test)
        except OSError as e:
            ui.error(f"Can't use that folder: {e}")
            continue
        core.set_home(work=os.path.abspath(p))
        ui.ok(f"Working folder: {os.path.abspath(p)}")
        return os.path.abspath(p)


def pick_site(work):
    sites_dir = os.path.join(work, "sites")
    os.makedirs(sites_dir, exist_ok=True)
    names = []
    for d in sorted(os.listdir(sites_dir)):
        cfg = core.load_json(os.path.join(sites_dir, d, "site.json"), None)
        if cfg:
            names.append(cfg.get("name", d))
    last = core.get_home().get("last_site")
    opts = [(str(i), n + ("   (last used)" if n == last else "")) for i, n in enumerate(names, 1)]
    opts += [("-", ""), ("n", "New site"), ("q", "Quit")]
    k = ui.menu("Choose a site", opts,
                sub="A site is one network (one customer / building). Each has its own switch list and records.")
    if k == "q":
        sys.exit(0)
    if k == "n":
        name = ui.ask("Name for this site (for example the customer's name)")
        site = core.Site(work, name)
        site.save()
        core.set_home(last_site=name)
        ui.ok(f"Created site '{name}'.")
        if ui.yes("Set up its switches now?", True):
            setup_switches(site)
        return site
    name = names[int(k) - 1]
    core.set_home(last_site=name)
    return core.Site(work, name)


# ===================================================================== helpers
def status_lines(site):
    st, snap, un = site.load_snapshot()
    plan = actions.load_plan(site) or {}
    pend = [i for i in plan.get("items", []) if i.get("status") == "approved"]
    lines = [f"Site: {site.name}    Switches: {len(site.switches)}    "
             f"Passwords: {'saved on this computer' if site.creds_saved() else 'asked each session'}"]
    if st:
        age = dt.datetime.now() - dt.datetime.strptime(st, "%Y-%m-%d_%H%M%S")
        lines.append(f"Latest backup: {st} ({analysis.fmt_dur(age.total_seconds())} ago, "
                     f"{len(snap)} read OK{', ' + str(len(un)) + ' failed' if un else ''})")
    else:
        lines.append("Latest backup: none yet")
    failed = site.failed_attempts()
    if failed:
        lines.append(f"Newer attempt(s) read no switches: {', '.join(failed[:3])}"
                     f"{' ...' if len(failed) > 3 else ''} (ignored; the checks use the backup above)")
    lines.append(f"Apply plan: {len(pend)} approved change(s) waiting" if pend else "Apply plan: empty")
    return lines


def need_switches(site):
    if not site.switches:
        ui.warn("This site has no switches yet. Set them up first (main menu, option 1).")
        ui.pause()
        return False
    return True


def ensure_creds(site, names=None):
    """Ask for any logins we don't have yet this session."""
    todo = [s for s in site.switches if (not names or s["name"] in names) and not site.has_creds(s)]
    if not todo:
        return True
    ui.say("")
    ui.info("Switch logins")
    ui.say("The tool needs the admin login for each switch. Passwords are kept in memory only,")
    ui.say("unless you choose to save them on this computer.")
    same = len(todo) == 1 or ui.yes("Do all the switches use the same username and password?", True)
    remember = None
    if same:
        user = ui.ask("Username", todo[0].get("username") or "araknis")
        pw = ui.ask_password("Password")
        remember = ui.yes("Save the password on this computer (plain text, in the site folder)?", False)
        for s in todo:
            site.set_creds(s["name"], user, pw, "", remember)
            s["username"] = user
    else:
        for s in todo:
            ui.say(f"\n{s['name']} ({s['ip']})")
            user = ui.ask("  Username", s.get("username") or "araknis")
            pw = ui.ask_password("  Password")
            if remember is None:
                remember = ui.yes("Save passwords on this computer (plain text, in the site folder)?", False)
            site.set_creds(s["name"], user, pw, "", remember)
            s["username"] = user
    site.save()
    return True


def need_snapshot(site):
    st, snap, un = site.load_snapshot()
    if not snap:
        ui.warn("There's no backup to look at yet. Run 'Back up configuration and logs' first.")
        ui.pause()
        return None
    age = (dt.datetime.now() - dt.datetime.strptime(st, "%Y-%m-%d_%H%M%S")).total_seconds()
    if age > 6 * 3600:
        ui.warn(f"Note: this is based on the backup from {st} ({analysis.fmt_dur(age)} ago). "
                "Run a new backup for current information.")
    return st, snap, un


def valid_ip(s):
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def resolve_ports(parsed, text):
    """'5', 'Gi0/5', '0/5', '3-6', '1/0/3,1/0/7' -> real port names on this switch."""
    names = sorted(parsed.get("ports", {}), key=port_key)
    if text.strip().lower() == "all":
        return names
    out = []
    for tok in re.split(r"[,\s]+", text.strip()):
        if not tok:
            continue
        m = re.match(r"^(\d+)-(\d+)$", tok)
        nums = list(range(int(m.group(1)), int(m.group(2)) + 1)) if m else None
        if nums:
            for n in nums:
                hit = [p for p in names if re.search(rf"(^|/){n}$", p)]
                if hit:
                    out.append(hit[0])
            continue
        if tok in names:
            out.append(tok)
            continue
        hit = [p for p in names if p.lower() == tok.lower() or p.lower().endswith("/" + tok.lower().split("/")[-1])
               and (tok.isdigit() or p.lower().endswith(tok.lower()))]
        if len(hit) == 1:
            out.append(hit[0])
        else:
            ui.warn(f"  '{tok}' doesn't match a port on this switch (ports look like {names[0] if names else '?'}).")
    return list(dict.fromkeys(out))


# ===================================================================== site setup
def site_menu(site):
    while True:
        k = ui.menu("SITE SETUP: switches and logins", [
            ("1", "Show the switch list"),
            ("2", "Set up the switch list from scratch (how many, IPs, logins)"),
            ("3", "Add a switch"),
            ("4", "Change one switch: name, IP, login, SSH/Telnet, or remove it"),
            ("5", "Re-enter the logins for ALL switches"),
            ("6", "Test the logins (and identify each switch)"),
            ("7", "Forget saved passwords"),
            ("-", ""), ("b", "Back")], sub=status_lines(site))
        if k == "b":
            return
        if k == "1":
            show_switches(site)
        elif k == "2":
            setup_switches(site)
        elif k == "3":
            add_switch(site)
            site.save()
        elif k == "4":
            edit_switch(site)
        elif k == "5":
            for s in site.switches:
                site._session_creds.pop(s["name"], None)
            if site.creds_saved() and ui.yes("Also remove the saved passwords file?", False):
                site.forget_saved_creds()
            ensure_creds(site)
        elif k == "6":
            test_logins(site)
        elif k == "7":
            site.forget_saved_creds()
            ui.ok("Saved passwords removed. You'll be asked for them next time.")
            ui.pause()


def show_switches(site):
    rows = [{"n": i, "name": s["name"], "ip": s["ip"], "via": s.get("transport", "ssh"),
             "user": s.get("username", ""), "type": s.get("model") or s.get("family") or "(not identified yet)"}
            for i, s in enumerate(site.switches, 1)]
    ui.clear()
    ui.header(f"Switches at {site.name}")
    ui.say(table(rows, [("n", "#"), ("name", "Name"), ("ip", "IP address"), ("via", "Via"),
                        ("user", "Username"), ("type", "Model")]) if rows else "No switches yet.")
    ui.say("")
    ui.pause()


def add_switch(site, n=None):
    label = f"Switch {n}" if n else "New switch"
    ui.say("")
    ui.info(label)
    while True:
        ip = ui.ask("  IP address")
        if not valid_ip(ip):
            ui.warn("  That isn't a valid IP address (example: 192.168.1.2).")
            continue
        if any(s["ip"] == ip for s in site.switches):
            ui.warn("  That IP is already in the list.")
            continue
        break
    default_name = f"switch-{ip.split('.')[-1]}"
    name = ui.ask("  Name (something you'll recognise, like 'core' or 'rack-2')", default_name)
    while any(s["name"] == name for s in site.switches):
        name = ui.ask("  That name is taken - choose another")
    via = ui.ask("  Connect with SSH or Telnet", "ssh").lower()
    via = "telnet" if via.startswith("t") else "ssh"
    site.switches.append({"name": name, "ip": ip, "transport": via, "username": ""})
    return name


def setup_switches(site):
    ui.clear()
    ui.header("Set up the switch list")
    if site.switches:
        ui.warn(f"This site already has {len(site.switches)} switch(es). Starting over replaces the list "
                "(backups already taken are kept).")
        if not ui.yes("Start the list over?", False):
            return
        site.switches = []
    count = ui.ask_int("How many switches are on this network", 1, 1, 64)
    for i in range(1, count + 1):
        add_switch(site, i)
    site.save()
    ensure_creds(site)
    if ui.yes("Test the logins now?", True):
        test_logins(site)


def edit_switch(site):
    if not need_switches(site):
        return
    show_list = "\n".join(f"  {i}. {s['name']} ({s['ip']})" for i, s in enumerate(site.switches, 1))
    ui.say(show_list)
    i = ui.ask_int("Which switch (number)", None, 1, len(site.switches)) - 1
    s = site.switches[i]
    user_now = site._session_creds.get(s["name"], (s.get("username", ""),))[0] or s.get("username", "")
    k = ui.menu(f"Change {s['name']} ({s['ip']})", [
        ("1", "Rename"), ("2", "Change IP address"),
        ("3", f"Change username and password (now: {user_now or 'not set'})"),
        ("4", f"Switch between SSH and Telnet (now: {s.get('transport', 'ssh')})"),
        ("5", "Remove from the list"), ("b", "Back")], clear=False)
    if k == "1":
        new = ui.ask("New name", s["name"])
        if new != s["name"] and any(x["name"] == new for x in site.switches):
            ui.warn("That name is already used.")
        else:
            site.rename_creds(s["name"], new)
            s["name"] = new
    elif k == "2":
        ip = ui.ask("New IP", s["ip"])
        if valid_ip(ip):
            s["ip"] = ip
            s.pop("family", None)
    elif k == "3":
        user = ui.ask("  Username", user_now or "araknis")
        pw = ui.ask_password("  Password")
        site.set_creds(s["name"], user, pw, "", site.creds_saved())
        s["username"] = user
        site.save()
        if ui.yes("Test this login now?", True):
            try:
                c = site.connect(s, timeout=12)
                c.close()
                ui.ok("  Login OK.")
            except Exception as e:
                ui.error(f"  FAILED - {e}")
            ui.pause()
    elif k == "4":
        s["transport"] = "telnet" if s.get("transport", "ssh") == "ssh" else "ssh"
        ui.ok(f"Now using {s['transport']}.")
    elif k == "5":
        if ui.yes(f"Remove {s['name']} from the list?", False):
            site.drop_creds(s["name"])
            site.switches.pop(i)
    site.save()


def test_logins(site):
    if not need_switches(site) or not ensure_creds(site):
        return
    ui.say("")
    ui.info("Testing each login (read-only) ...")
    rejected, fell_back = [], []
    for s in site.switches:
        ui.say(f"  {s['name']:<20} {s['ip']:<16} ", )
        try:
            cli = site.connect(s, timeout=12)
            fam = core.detect(cli)
            model = ""
            if fam == "iss":
                o = cli.run("show system information", timeout=20)
                m = re.search(r"Switch Name\s*:\s*(.+)", o)
                model = m.group(1).strip() if m else "Araknis"
            elif fam == "fastpath":
                o = cli.run("show version", timeout=20)
                m = re.search(r"Machine Model\.+\s*(.+)", o)
                model = m.group(1).strip() if m else "FASTPATH"
            elif fam == "rtk":
                model = "Araknis AN-210/310"
            fb = getattr(cli, "fell_back", False)
            cli.close()
            s["family"], s["model"] = fam, model
            if fb:
                fell_back.append(s)
            label = {"iss": "Araknis AN-2xx/3xx/4xx command set", "fastpath": "FASTPATH command set (Araknis AN-9xx / Netgear)", "rtk": "AN-210/310 command set, read-only"}.get(fam, "UNKNOWN command set")
            ui.ok(f"      OK  - {model}  ({label})" + ("  - over TELNET, SSH isn't answering" if s in fell_back else ""))
            if fam == "unknown":
                ui.warn("      This switch didn't answer like a supported model. It will be skipped in checks.")
        except Exception as e:
            ui.error(f"      FAILED - {e}")
            if "rejected" in str(e):
                rejected.append(s)
            elif "never answered" in str(e):
                ui.note("      SSH on this switch is stuck and Telnet is off. Turn SSH off and on again in the "
                        "switch's web page, or wait a few minutes, then test again.")
    if fell_back:
        ui.say("")
        ui.warn("SSH didn't answer on: " + ", ".join(s["name"] for s in fell_back) + ". Telnet worked instead.")
        ui.say("SSH on a switch can get stuck (for example after many dropped VPN sessions). Turning SSH off and")
        ui.say("on in the switch's web page usually clears it. Until then the tool falls back to Telnet by itself.")
        if ui.yes("Use Telnet for these switches from now on?", False):
            for s in fell_back:
                s["transport"] = "telnet"
    for s in rejected:
        used = site._session_creds.get(s["name"], (s.get("username", ""),))[0]
        ui.say("")
        ui.warn(f"{s['name']} ({s['ip']}) rejected username '{used}' and the password typed for it.")
        if ui.yes("Type the login for this switch again?", True):
            user = ui.ask("  Username", used or "araknis")
            pw = ui.ask_password("  Password")
            site.set_creds(s["name"], user, pw, "", site.creds_saved())
            s["username"] = user
            try:
                c = site.connect(s, timeout=12)
                c.close()
                ui.ok("      OK now.")
            except Exception as e:
                ui.error(f"      Still failing - {e}")
                site._session_creds.pop(s["name"], None)
        else:
            site._session_creds.pop(s["name"], None)
    site.save()
    ui.say("")
    ui.pause()


# ===================================================================== diagnostics
def diagnostics_menu(site):
    while True:
        k = ui.menu("DIAGNOSTICS  (read-only: nothing here changes your switches)", [
            ("1", "Back up configuration and logs from every switch"),
            ("2", "Spanning-tree summary (changes, root, what the logs show)"),
            ("3", "Ports, VLANs and spanning tree for one switch"),
            ("4", "Check for problems"),
            ("5", "Review suggested fixes and approve them into the apply plan"),
            ("6", "Monitor spanning tree live"),
            ("7", "Network diagram (opens in your web browser)"),
            ("8", "Previous backups and saved reports"),
            ("9", "ARP / broadcast storm check (measures broadcasts per second, live)"),
            ("-", ""), ("b", "Back to main menu")], sub=status_lines(site))
        if k == "b":
            return
        if not need_switches(site):
            continue
        {"1": do_backup, "2": stp_summary, "3": port_view, "4": show_findings, "5": approve_fixes,
         "6": do_monitor, "7": do_diagram, "8": history, "9": do_storm}[k](site)


def do_backup(site):
    if not ensure_creds(site):
        return
    ui.clear()
    ui.header("Back up configuration and logs", "Read-only. Reads every switch at the same time.")
    progress_state = {}

    def progress(name, i, n, c):
        progress_state[name] = f"{c[:46]}"
        sys.stdout.write("\r" + " " * (ui.width() - 1) + "\r" +
                         "  working: " + ", ".join(f"{k}: {v}" for k, v in list(progress_state.items())[-2:])[:ui.width() - 12])
        sys.stdout.flush()

    st, snap, un = core.collect_all(site, progress=progress)
    sys.stdout.write("\r" + " " * (ui.width() - 1) + "\r")
    ui.say("")
    for s in site.switches:
        if s["name"] in snap:
            d = snap[s["name"]]
            extra = f"  (session stalled {d['stalls']}x - see the VPN note in Help)" if d.get("stalls") else ""
            ui.ok(f"  {s['name']:<22} OK   {d.get('model') or ''}{extra}")
            for n in d.get("notes", []):
                ui.note(f"      note: {n}")
        elif s["name"] in un:
            ui.error(f"  {s['name']:<22} FAILED: {un[s['name']]}")
    aps, ap_err = site.load_aps(st)
    for n in sorted(aps):
        a = aps[n]
        ui.ok(f"  {n:<22} OK   {a.get('model') or 'AP'}  up {a.get('uptime') or '?'}")
    for n, why in sorted(ap_err.items()):
        ui.warn(f"  {n:<22} AP not read: {why}")
    if any(d.get("stalls") for d in snap.values()):
        ui.warn("\nSome sessions stalled. If you're connected over VPN, use Main menu > 7 (VPN check / fix).")
    folder = site.path("backups", st)
    ui.say("")
    ui.say(f"Saved in: {folder}")
    ui.say("Each switch has a .txt (everything it said), a .parsed.json and a session log.")
    write_report(site, st, snap, un)
    ui.say("")
    if snap and ui.yes("Show the problem check now?", True):
        show_findings(site)
    else:
        ui.pause()


def analyse(site, st, snap, un):
    """Run the checks with real times: the backup's stamp and any monitor-mode events."""
    aps, ap_err = site.load_aps(st)
    prev = None
    older = [b for b in site.backups() if b < st and site.backup_has_data(b)]
    if older:
        pst, psnap, _ = site.load_snapshot(older[0])
        prev = (pst, psnap)
    return analysis.analyse(snap, unreachable=un, stamp=st, monitor=monitor.load_events(site.dir),
                            storm=storm.latest(site.dir), aps=aps, ap_errors=ap_err, prev=prev)


def write_report(site, st, snap, un):
    topo, F = analyse(site, st, snap, un)
    rows = analysis.stp_summary_rows(snap, topo)
    lines = [f"{site.name} - network check from backup {st}", "=" * 70, BETA_NOTE, "",
             "SPANNING TREE", table(rows, [("switch", "Switch"), ("role", "Role"), ("priority", "Prio"),
                                           ("tc_count", "Topology changes"), ("rate", "Rate"),
                                           ("since", "Last change"), ("root_changes", "Root changes"),
                                           ("log_stp", "STP lines in log"), ("log_span", "Log covers")]), "",
             f"Root switch: {topo['root_switch'] or topo['root_mac'] or 'unknown'}", "",
             "FINDINGS", ""]
    for f in F:
        lines.append(f"[{f['severity']}] {f['id']}  {f['switch'] or 'network'} {f['port'] or ''}".rstrip())
        lines.append(f"    {f['title']}")
        lines.append(f"    Last seen: {analysis.fmt_last(f)}")
        lines.append(f"    {f['detail']}")
        for x in f["fixes"]:
            lines.append(f"    Suggested fix: {analysis.describe(x)}")
        lines.append("")
    p = site.path("reports", f"check_{st}.txt")
    with open(p, "w") as fh:
        fh.write("\n".join(lines))
    return p


def stp_summary(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    topo, F = analyse(site, st, snap, un)
    rows = analysis.stp_summary_rows(snap, topo)
    txt = [table(rows, [("switch", "Switch"), ("role", "Role"), ("priority", "Prio"),
                        ("tc_count", "Topology chg"), ("rate", "Rate"), ("since", "Last change"),
                        ("root_changes", "Root chg"), ("log_stp", "STP in log"), ("log_span", "Log covers"),
                        ("log_level", "Log level")]), ""]
    txt.append(f"Root switch: {topo['root_switch'] or topo['root_mac'] or 'unknown'}")
    txt.append("")
    txt.append("How to read this:")
    txt.append("  Topology chg = how many times spanning tree has re-converged since the switch started.")
    txt.append("  Rate         = average per day (only for switches that report their uptime).")
    txt.append("  Root chg     = how many times the root switch has changed (Netgear / AN-9xx only).")
    txt.append("  STP in log   = spanning-tree lines in the switch's log, and the time span the log covers.")
    txt.append("                 Many Araknis switches only log 'Critical' events, so their logs show none.")
    for n, d in snap.items():
        hist = d.get("stp", {}).get("root_history") or []
        if hist:
            txt.append("")
            txt.append(f"Root history on {n} (newest first, switch clock):")
            for h in hist[:20]:
                who = topo["by_mac"].get(h["root_mac"], h["root_mac"])
                txt.append(f"   {h['time'].replace('T', ' ')}   root = {who}")
        lines = d.get("logs", {}).get("stp_lines") or []
        if lines:
            txt.append("")
            txt.append(f"Spanning-tree lines in {n}'s log (newest first):")
            txt += ["   " + l.strip()[:150] for l in lines[:25]]
    ui.clear()
    ui.page("\n".join(txt), f"SPANNING-TREE SUMMARY  (backup {st})")


def port_view(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    topo, F = analyse(site, st, snap, un)
    names = list(snap)
    ui.say("")
    for i, n in enumerate(names, 1):
        ui.say(f"  {i}. {n}")
    i = ui.ask_int("Which switch", 1, 1, len(names)) - 1
    n = names[i]
    d = snap[n]
    show_all = ui.yes("Include ports with no link?", False)
    up = topo["uplinks"][n]
    nb = {o["local"]: o for o in topo["others"].get(n, [])}
    flags = {}
    for f in F:
        if f["switch"] == n and f.get("port"):
            flags.setdefault(f["port"], f["severity"])
    rows = []
    for pn in sorted(d["ports"], key=port_key):
        p = d["ports"][pn]
        if not show_all and not p.get("link"):
            continue
        if pn in up:
            conn = f"SWITCH {up[pn][0]} {up[pn][1]}"
        elif pn in nb:
            o = nb[pn]
            conn = f"{o['kind'].upper()} {o.get('sysname') or o['chassis']}"
        else:
            conn = " - ".join(x for x in (p.get("desc"), f"{p.get('macs')} MAC(s)" if p.get("macs") else "") if x)
        edge = "yes" if p.get("edge_cfg") else ("no" if p.get("edge_cfg") is False else "?")
        if p.get("edge_cfg") and d.get("family") == "iss" and p.get("link") and p.get("oper_edge") is False:
            edge = "pending"
        if d.get("family") == "rtk" and p.get("oper_edge") is not None:
            edge = "active" if p["oper_edge"] else "no"
        rows.append({"port": pn, "link": (p.get("speed") or "up") if p.get("link") else "down",
                     "stp": f"{p.get('stp_role', '')} {p.get('stp_state', '')}".strip(), "edge": edge,
                     "pvid": p.get("pvid") or "", "untag": ",".join(map(str, p.get("untagged", []))),
                     "tag": ",".join(map(str, p.get("tagged", []))), "frame": (p.get("frame_type") or "")[:18],
                     "conn": conn[:34], "flag": flags.get(pn, "")})
    stp = d.get("stp", {})
    head = (f"{n}  {d.get('ip')}  {d.get('model')}  fw {d.get('firmware')}\n"
            f"Spanning tree: {stp.get('mode')}, priority {stp.get('bridge_prio')}, "
            f"{'THIS IS THE ROOT' if stp.get('is_root') else 'root port ' + str(stp.get('root_port'))}, "
            f"{stp.get('tc_count')} topology changes, last {analysis.fmt_dur(stp.get('tc_since_s'))} ago\n"
            f"VLANs on this switch: " + ", ".join(f"{k}{' (' + v + ')' if v else ''}" for k, v in d.get("vlans", {}).items()) + "\n")
    body = table(rows, [("port", "Port"), ("link", "Link"), ("stp", "STP role/state"), ("edge", "Edge"),
                        ("pvid", "PVID"), ("untag", "Untagged"), ("tag", "Tagged"), ("frame", "Accepts"),
                        ("conn", "Connected to"), ("flag", "Flag")])
    legend = ("\nEdge: yes = edge/PortFast set, pending = set but waits for the link to bounce (Araknis), "
              "no = not set.\nOn AN-210/310: active / no = what the port is doing right now.\nFlag: the most serious finding on that port (see 'Check for problems').")
    ui.clear()
    ui.page(head + "\n" + body + "\n" + legend, f"PORTS, VLANS AND SPANNING TREE  (backup {st})")


def show_findings(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    topo, F = analyse(site, st, snap, un)
    if not F:
        ui.ok("No problems found.")
        ui.pause()
        return
    counts = {s: sum(1 for f in F if f["severity"] == s) for s in analysis.SEV_ORDER}
    out = [f"{counts['HIGH']} high, {counts['MEDIUM']} medium, {counts['LOW']} low, {counts['INFO']} for information",
           "Sorted by severity, then most recent first. Times are this computer's local time.",
           ui.yellow(BETA_NOTE), ""]
    col = {"HIGH": ui.red, "MEDIUM": ui.yellow, "LOW": ui.blue, "INFO": ui.dim}
    for f in F:
        out.append(col[f["severity"]](f"[{f['severity']}] {f['id']}  {f['switch'] or 'network'}"
                                      f"{'  port ' + f['port'] if f.get('port') else ''}"))
        out.append("   " + ui.bold(f["title"]))
        out.append("   Last seen: " + (ui.bold(analysis.fmt_last(f)) if f.get("last") else ui.dim(analysis.fmt_last(f))))
        out += _wrap(f["detail"], "   ")
        for x in f["fixes"]:
            out.append("   " + ui.green("Suggested fix: " + analysis.describe(x)))
        out.append("")
    fixable = sum(len(f["fixes"]) for f in F)
    if fixable:
        out.append(ui.bold(f"{fixable} suggested fix(es). To use them: Diagnostics > 5 (review and approve), "
                           "then Actions > apply."))
    rp = write_report(site, st, snap, un)
    out.append(f"This list is also saved as: {rp}")
    ui.clear()
    ui.page("\n".join(out), f"PROBLEM CHECK  (backup {st})")


def _wrap(text, indent, width=None):
    width = (width or ui.width()) - len(indent) - 1
    words, line, out = text.split(), "", []
    for w in words:
        if len(line) + len(w) + 1 > width:
            out.append(indent + line)
            line = w
        else:
            line = (line + " " + w).strip()
    if line:
        out.append(indent + line)
    return out


def approve_fixes(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    topo, F = analyse(site, st, snap, un)
    cands = []
    for f in F:
        for x in f["fixes"]:
            cands.append(dict(x, why=f["title"], finding=f["id"], severity=f["severity"]))
    ui.clear()
    ui.header("REVIEW SUGGESTED FIXES", "Approving only adds them to the apply plan. Nothing is sent to a switch here.")
    ui.warn(BETA_NOTE)
    if not cands:
        ui.ok("There are no automatic fixes to approve. (Some findings need a person to decide - see the problem check.)")
        ui.pause()
        return
    plan = actions.load_plan(site) or {"items": []}
    already = [i for i in plan.get("items", []) if i.get("status") == "approved"]
    for i, c in enumerate(cands, 1):
        dup = any(a["op"] == c["op"] and a["switch"] == c["switch"] and a.get("port") == c.get("port")
                  and a.get("vlan") == c.get("vlan") and a.get("value") == c.get("value") for a in already)
        tag = ui.dim("  (already in the plan)") if dup else ""
        warn = ui.yellow("  [disconnects the device]") if c["op"] == "bounce" else ""
        ui.say(f"  {i:>3}. [{c['severity']:<6}] {c['switch']}: {analysis.describe(c)}{warn}{tag}")
        ui.note(f"        because: {c['why']}  ({c['finding']})")
    ui.say("")
    ui.say("Type the numbers to approve (for example: 1,3,5-8), 'all', or press Enter for none.")
    ui.say(ui.dim("'all' leaves out port bounces - approve those by number if you want them."))
    a = ui.ask("Approve", "", allow_blank=True).strip().lower()
    if not a:
        ui.info("Nothing approved.")
        ui.pause()
        return
    pick = []
    if a == "all":
        pick = [c for c in cands if c["op"] != "bounce"]
    else:
        for tok in re.split(r"[,\s]+", a):
            m = re.match(r"^(\d+)(?:-(\d+))?$", tok)
            if not m:
                continue
            lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
            pick += [cands[j - 1] for j in range(lo, hi + 1) if 1 <= j <= len(cands)]
    if not pick:
        ui.warn("Nothing matched.")
        ui.pause()
        return
    who = ui.ask("Your name or initials (recorded in the plan)", core.get_home().get("approver", ""))
    core.set_home(approver=who)
    items = [{k: v for k, v in c.items() if k in ("op", "switch", "port", "vlan", "value", "why", "finding")} for c in pick]
    plan = actions.new_plan(site, items, who, st)
    pend = [i for i in plan["items"] if i.get("status") == "approved"]
    ui.ok(f"Approved. The apply plan now has {len(pend)} change(s) waiting.")
    ui.say("Go to the ACTIONS menu (main menu, option 3) to preview and apply them.")
    ui.pause()


def do_monitor(site):
    if not ensure_creds(site):
        return
    st, snap, un = site.load_snapshot()
    by_mac = {}
    for n, d in snap.items():
        for m in (d.get("mac"), d.get("stp", {}).get("bridge_mac")):
            if m:
                by_mac[m] = n
    iv = ui.ask_int("Seconds between checks (10-300)", 15, 10, 300)
    mins = ui.ask_int("Stop by itself after how many minutes? (0 = only when you press Q)", 0, 0, 1440)
    # ARP over a VPN: the tunnel is routed, so the site's ARP never reaches this computer.
    # Measure it on a Mac at the site instead (the Savant host), over key-based SSH.
    cur = site.meta.get("arp_host") or ""
    ui.say("")
    ui.say("ARP can't be captured on this computer over the VPN (a VPN only carries routed traffic,")
    ui.say("not the site's broadcasts). The monitor always reads the broadcast counter on the router's")
    ui.say("switch port. It can also read the ARP counters of a Mac at the site, e.g. the Savant host,")
    ui.say("over SSH with your key (read-only: netstat -s -p arp).")
    a = ui.ask("Mac at the site for ARP counters (user@ip, '-' for none)", cur or "-")
    arp_host = None if a.strip() in ("", "-") else a.strip()
    if (arp_host or "") != cur:
        site.meta["arp_host"] = arp_host or ""
        site.save()
    if arp_host:
        try:
            monitor.host_arp(arp_host)
            ui.ok(f"ARP counters readable on {arp_host}.")
        except Exception as e:
            ui.warn(f"Can't read ARP counters on {arp_host} ({str(e)[:70]}). "
                    "It needs key-based SSH (no password). Carrying on without it.")
            arp_host = None
    wifi_aps = []
    aps, _ = site.load_aps(st)
    if aps and ui.yes(f"Also track Wi-Fi clients on the {len(aps)} access points (join/leave/roam, once a minute)?", True):
        from . import apcollect, apclients
        for a in aps.values():
            if not a.get("ip"):
                continue
            u, pw = apcollect.ap_login(site, a)
            if pw:
                wifi_aps.append({"name": a["name"], "ip": a["ip"], "user": u, "password": pw,
                                 "kind": apclients.kind_for(a.get("model"))})
        if not wifi_aps:
            ui.warn("No AP login saved; Wi-Fi tracking skipped.")
    ui.say("Starting. Press Q (or Enter) to stop and come back to this menu.")
    logp, changes, evp = monitor.run(site, ui, iv, by_mac, snap, arp_host=arp_host, wifi_aps=wifi_aps,
                                     max_minutes=mins)
    ui.say("")
    ui.ok(f"Monitor stopped. {len(changes)} event(s) recorded.")
    ui.say(f"Event log:     {logp}")
    ui.say(f"Evidence file: {evp}")
    if wifi_aps:
        ui.say(f"Wi-Fi log:     {site.path('monitor', 'wifi_' + __import__('datetime').date.today().strftime('%Y-%m-%d') + '.log')}")
    ui.say("The evidence file has every reading of this run (spanning tree, CPU, broadcasts, ARP) and")
    ui.say("opens in Excel/Numbers - it's the file to hand to Araknis support.")
    ui.say("The events are also shown in the network diagram (Diagnostics > 7).")
    ui.pause()


def do_storm(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    if not ensure_creds(site):
        return
    ui.clear()
    ui.header("ARP / BROADCAST STORM CHECK  (read-only)")
    ui.say("Reads every switch's broadcast counters twice and works out broadcasts per second on")
    ui.say("every port. Switches count all broadcasts, not ARP on its own, but on these networks ARP")
    ui.say("is nearly all of it. Uses the port list from the last backup.")
    ui.say("")
    iv = ui.ask_int("Seconds between the two readings (30-600; longer is more accurate)", 60, 30, 600)
    lock = threading.Lock()

    def progress(name, what):
        with lock:
            ui.say(f"  {name:<22} {what}")
    ui.say("")
    res = storm.run(site, snap, iv, progress)
    net = res["network_rate"]
    n_read, n_all = len(res["switches_read"]), res.get("switches_total", len(res["switches_read"]))
    if not n_read:
        out = [f"Tried at {res['time']}.", "",
               ui.red(ui.bold("No switch could be read, so there is no measurement.")),
               "  Check that this computer is on the switches' network (or VPN) and that the logins",
               "  work (Site setup > Test the logins), then run the check again.", ""]
        for n, e in res["errors"].items():
            out.append(ui.red(f"  Could not read {n}: {e}"))
        out += ["", f"Record of this attempt: {res['path']}",
                "It isn't used by the problem check (Diagnostics > 4)."]
        txt = os.path.splitext(res["path"])[0] + ".txt"
        with open(txt, "w") as fh:
            fh.write("\n".join(strip_ansi(l) for l in out))
        ui.clear()
        ui.page("\n".join(out), "ARP / BROADCAST STORM CHECK")
        return
    sev = storm.level(net, None, storm.NET_MEDIUM, storm.NET_HIGH)
    verdict = {"HIGH": ui.red("BROADCAST (ARP) STORM"), "MEDIUM": ui.yellow("HIGHER THAN IT SHOULD BE"),
               None: ui.green("NORMAL")}[sev]
    out = [f"Measured over {iv} seconds, {res['time']}.", "",
           ui.bold(f"Every device on the network is receiving about {net:.0f} broadcasts a second:  ") + verdict,
           "  (a quiet network is usually under 20 a second; Wi-Fi lighting and switch CPUs",
           f"   start to suffer above about {storm.NET_MEDIUM})"]
    if n_read < n_all:
        out.append(ui.yellow(f"  Only {n_read} of {n_all} switches could be read (see below), so the real figure "
                             "may be higher."))
    out += ["", ui.bold("Where broadcast comes into the network"),
            f"  {'Switch':<20}{'Port':<9}{'Per second':>11}   Connected to"]
    entry = [x for x in res["ports"] if not x["switch_link"]]
    top = max([x["rate"] for x in entry] or [1]) or 1
    for x in entry[:12]:
        bar = "#" * max(0, int(20 * x["rate"] / top)) if x["rate"] >= 1 else ""
        line = f"  {x['switch'][:19]:<20}{x['port']:<9}{x['rate']:>11.1f}   {x['what'][:40]:<40} {bar}"
        lv = storm.level(x["rate"], storm.PORT_LOW, storm.PORT_MEDIUM, storm.PORT_HIGH)
        out.append(ui.red(line) if lv == "HIGH" else ui.yellow(line) if lv in ("MEDIUM", "LOW") else line)
    links = [x for x in res["ports"] if x["switch_link"]][:6]
    if links:
        out += ["", ui.bold("Links between your switches") + " (broadcast passing through, for reference)"]
        out += [f"  {x['switch'][:19]:<20}{x['port']:<9}{x['rate']:>11.1f}   {x['what'][:40]}" for x in links]
    for n, e in res["errors"].items():
        out.append(ui.red(f"  Could not read {n}: {e}"))
    if entry and entry[0]["rate"] >= storm.PORT_LOW:
        e0 = entry[0]
        out += ["", ui.bold("What to do")]
        if e0["what"].startswith("router"):
            out += _wrap("Most broadcast comes from the router. Araknis routers keep every address they have "
                         "ever seen in their ARP list and keep asking for them, including devices that are long "
                         "gone; network scans (OvrC, System Monitor, lighting discovery) add to that list. "
                         "Rebooting the router clears it. Run this check again afterwards to compare.", "  ")
        else:
            out += _wrap(f"Look at what is on {e0['switch']} port {e0['port']}: a device stuck in a loop, a "
                         "misbehaving device, or something scanning the network.", "  ")
    out += ["", "To see the ARP itself, capture with Wireshark on a port mirror or on this computer:",
            "  arp.opcode == 1                       every ARP question",
            "  arp.opcode == 1 && eth.src == <MAC>   the questions one device is asking",
            "", f"Saved: {res['path']}",
            "The result is also included in Diagnostics > 4 (Check for problems)."]
    txt = os.path.splitext(res["path"])[0] + ".txt"
    with open(txt, "w") as fh:
        fh.write("\n".join(strip_ansi(l) for l in out))
    ui.clear()
    ui.page("\n".join(out), "ARP / BROADCAST STORM CHECK")


def do_diagram(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    topo, F = analyse(site, st, snap, un)
    mon = monitor.load_events(site.dir)
    html = diagram.build(site.name, snap, topo, F, st, un, monitor=mon, aps=site.load_aps(st)[0])
    p = site.path("reports", f"network_map_{st}.html")
    with open(p, "w") as fh:
        fh.write(html)
    ui.ok(f"Diagram saved: {p}")
    if ui.open_browser(p):
        ui.say("Opened in your web browser. Use the browser's Print to save it as a PDF.")
    else:
        ui.say("Open that file in any web browser.")
    ui.pause()


def history(site):
    lst = site.backups()
    k = ui.menu("PREVIOUS BACKUPS AND REPORTS", [
        ("1", f"Open the site folder ({site.dir})"),
        ("2", "Use an older backup for the checks / diagram"),
        ("3", "Re-read a backup's raw files (after updating this tool)"),
        ("b", "Back")], sub=[f"{len(lst)} backup(s): " + ", ".join(lst[:6]) + (" ..." if len(lst) > 6 else "")])
    if k == "1":
        if not ui.open_path(site.dir):
            ui.say(site.dir)
            ui.pause()
    elif k in ("2", "3") and lst:
        for i, s in enumerate(lst[:20], 1):
            ui.say(f"  {i}. {s}")
        i = ui.ask_int("Which backup", 1, 1, min(20, len(lst))) - 1
        if k == "3":
            core.reparse_backup(site, lst[i])
            ui.ok("Re-read.")
            ui.pause()
            return
        st, snap, un = site.load_snapshot(lst[i])
        topo, F = analyse(site, st, snap, un)
        p = write_report(site, st, snap, un)
        mon = monitor.load_events(site.dir)
        html = diagram.build(site.name, snap, topo, F, st, un, monitor=mon, aps=site.load_aps(st)[0])
        hp = site.path("reports", f"network_map_{st}.html")
        with open(hp, "w") as fh:
            fh.write(html)
        ui.ok(f"Report: {p}")
        ui.ok(f"Diagram: {hp}")
        ui.open_browser(hp)
        ui.pause()


# ===================================================================== actions
WARNING = [
    "ACTIONS CHANGE THE CONFIGURATION OF LIVE SWITCHES.",
    "",
    "A wrong change can disconnect devices, interrupt audio/video and Wi-Fi, or cut off",
    "your own connection to the switch. Before you continue:",
    "  * run a fresh backup (Diagnostics > 1), and export a config backup from each",
    "    switch's web page or OvrC (Araknis switches can't export it over the command line)",
    "  * do this when the customer isn't using the system",
    "  * change one switch at a time and check the result before moving on",
    "",
    "Every change shows the exact commands first and waits for you to type CONFIRM.",
    "Changes are only saved to the switch's startup configuration when you say so.",
]


def actions_menu(site):
    ui.clear()
    ui.banner_warning(WARNING)
    ui.say("")
    if not ui.confirm_word("YES", "Type YES to open the Actions menu (anything else goes back)"):
        return
    while True:
        plan = actions.load_plan(site) or {"items": []}
        pend = [i for i in plan["items"] if i.get("status") == "approved"]
        k = ui.menu("ACTIONS  (these change your switches)", [
            ("1", f"Review the apply plan ({len(pend)} approved change(s) waiting)"),
            ("2", "Preview the exact commands (dry run - nothing is sent)"),
            ("3", "Apply the plan, one switch at a time"),
            ("4", "Add a change by hand (edge port, VLAN, priority, ...)"),
            ("5", "Save the configuration on a switch"),
            ("6", "Remove items from the plan / clear it"),
            ("-", ""), ("b", "Back to main menu")],
            sub=status_lines(site) + [ui.red("Changes made here affect the live network.")])
        if k == "b":
            return
        {"1": review_plan, "2": dry_run, "3": apply_plan, "4": manual_change,
         "5": save_switch, "6": edit_plan}[k](site)


def _pending(site):
    plan = actions.load_plan(site) or {"items": []}
    return plan, [i for i in plan["items"] if i.get("status") == "approved"]


def review_plan(site):
    plan, pend = _pending(site)
    ui.clear()
    ui.header("APPLY PLAN", [f"Approved by: {plan.get('approved_by', '-')}   last updated: {plan.get('updated', '-')}",
                             f"Based on backup: {plan.get('based_on_backup', '-')}"])
    ui.warn(BETA_NOTE)
    if not plan["items"]:
        ui.say("The plan is empty. Approve suggested fixes in Diagnostics > 5, or add one by hand (option 4).")
    for i in plan["items"]:
        st = i.get("status")
        colr = {"approved": ui.bold, "applied": ui.green, "failed": ui.red, "blocked": ui.yellow,
                "removed": ui.dim, "check": ui.yellow}.get(st, str)
        ui.say(colr(f"  {i['id']}  [{st:<8}] {i['switch']}: {analysis.describe(i)}"))
        if i.get("why"):
            ui.note(f"        because: {i['why']}")
        if i.get("result"):
            ui.note(f"        result: {i['result']}")
    ui.say("")
    ui.pause()


def dry_run(site):
    plan, pend = _pending(site)
    st, snap, un = site.load_snapshot()
    topo = analysis.build_topology(snap) if snap else {"uplinks": {}}
    ui.clear()
    ui.header("DRY RUN - exact commands (nothing is sent)")
    ui.warn(BETA_NOTE)
    if not pend:
        ui.say("Nothing approved in the plan.")
    for sw in site.switches:
        items = [i for i in pend if i["switch"] == sw["name"]]
        if not items:
            continue
        parsed = snap.get(sw["name"])
        fam = (parsed or {}).get("family") or sw.get("family")
        ui.say(ui.bold(f"\n{sw['name']} ({sw['ip']})"))
        ok = []
        for it in items:
            why = actions.check_item(it, parsed, topo["uplinks"].get(sw["name"], {}))
            if why:
                ui.warn(f"  [{it['id']}] will be BLOCKED: {why}")
            else:
                ok.append(it)
                ui.say(f"  [{it['id']}] {analysis.describe(it)}")
        if ok and fam in ("iss", "fastpath"):
            lines, save = actions.commands_for(fam, ok)
            for l in lines:
                ui.say("      " + l)
            ui.note(f"      (save, only if you choose: {save})")
        elif ok:
            ui.warn("  Run a backup first so the tool knows which command set this switch uses.")
    ui.say("")
    ui.pause()


def apply_plan(site):
    plan, pend = _pending(site)
    if not pend:
        ui.warn("Nothing approved in the plan.")
        ui.pause()
        return
    if not ensure_creds(site):
        return
    st, snap, un = site.load_snapshot()
    by_mac = {}
    for n, d in snap.items():
        for m in (d.get("mac"), d.get("stp", {}).get("bridge_mac")):
            if m:
                by_mac[m] = n
    sws = [s for s in site.switches if any(i["switch"] == s["name"] for i in pend)]
    ui.clear()
    ui.header("APPLY THE PLAN")
    ui.warn(BETA_NOTE)
    for i, s in enumerate(sws, 1):
        n = sum(1 for it in pend if it["switch"] == s["name"])
        ui.say(f"  {i}. {s['name']} ({s['ip']}) - {n} change(s)")
    ui.say("")
    ui.say("Changes are applied one switch at a time. Pick the switch to do now.")
    ui.say(ui.dim("Tip: start with the switch furthest from you, so a mistake can't cut off your path to the others."))
    i = ui.ask_int("Which switch (0 = cancel)", 0, 0, len(sws))
    if i == 0:
        return
    sw = sws[i - 1]
    items = [it for it in pend if it["switch"] == sw["name"]]
    results = actions.apply_switch(site, sw, items, snap.get(sw["name"]), by_mac, ui)
    by_id = {it["id"]: (stt, msg) for it, stt, msg in results}
    for it in plan["items"]:
        if it["id"] in by_id:
            stt, msg = by_id[it["id"]]
            it["status"], it["result"] = stt, msg
            it["when"] = dt.datetime.now().isoformat(timespec="seconds")
    actions.save_plan(site, plan)
    ui.say("")
    ui.say("Next: run a fresh backup and the problem check (Diagnostics) to confirm,")
    ui.say("and watch it in monitor mode for a while.")
    ui.pause()


def manual_change(site):
    r = need_snapshot(site)
    if not r:
        return
    st, snap, un = r
    names = list(snap)
    ui.clear()
    ui.header("ADD A CHANGE BY HAND", "It goes into the apply plan; nothing is sent yet.")
    for i, n in enumerate(names, 1):
        ui.say(f"  {i}. {n}  ({snap[n].get('model')})")
    sw = names[ui.ask_int("Which switch", 1, 1, len(names)) - 1]
    d = snap[sw]
    fam = d.get("family")
    if fam == "rtk":
        ui.warn(actions.parsers.an210.NO_CHANGES + ".")
        ui.pause()
        return
    ops = [("1", "Make ports edge ports (PortFast / edgeport)"),
           ("2", "Remove the edge setting from ports"),
           ("3", "Add a VLAN to ports as TAGGED"),
           ("4", "Remove ports from a VLAN"),
           ("5", "Let ports accept tagged frames (acceptable-frame-type all)"),
           ("6", "Set a port's native VLAN (PVID)"),
           ("7", "Set the switch's spanning-tree priority"),
           ("8", "Bounce ports (turn off and on - devices disconnect, PoE devices reboot)"),
           ("9", "Add a VLAN to ports as UNTAGGED (syntax not yet proven on Araknis)")]
    if fam == "fastpath":
        ops.append(("10", "Turn on BPDU Guard"))
    if fam == "iss":
        ops.append(("11", "Set ports' spanning-tree port priority (Araknis support's advice: 0 on all ports)"))
    ops.append(("12", "Set ports as switch links (edge and auto-edge off)"))
    ops.append(("b", "Back"))
    k = ui.menu(f"What change on {sw}?", ops, clear=False)
    if k == "b":
        return
    opmap = {"1": "edge_on", "2": "edge_off", "3": "vlan_add_tagged", "4": "vlan_remove", "5": "frame_all",
             "6": "pvid", "7": "stp_priority", "8": "bounce", "9": "vlan_add_untagged", "10": "bpduguard_on",
             "11": "port_priority", "12": "switch_link"}
    op = opmap[k]
    items = []
    if op == "stp_priority":
        ui.say("Lower wins. Core/root switch: 4096. Backup root: 8192. Everything else can stay at 32768.")
        v = ui.ask_int("Priority (multiple of 4096, 0-61440)", 4096, 0, 61440)
        items.append({"op": op, "switch": sw, "value": v})
    elif op == "bpduguard_on":
        items.append({"op": op, "switch": sw})
    else:
        ui.say(f"Ports look like: {', '.join(sorted(d['ports'], key=port_key)[:4])} ...  "
               "(you can type 5, 3-9, a list, or all)")
        ports = resolve_ports(d, ui.ask("Ports"))
        if not ports:
            return
        vlan = value = None
        if op in ("vlan_add_tagged", "vlan_remove", "vlan_add_untagged"):
            vlan = ui.ask_int(f"VLAN number (exists here: {', '.join(map(str, d.get('vlans', {})))})", None, 1, 4094)
        if op == "pvid":
            value = ui.ask_int("Native VLAN (PVID)", 1, 1, 4094)
        if op == "port_priority":
            value = ui.ask_int("Port priority (0-240 in steps of 16; default 128)", 0, 0, 240)
        for p in ports:
            items.append({"op": op, "switch": sw, "port": p, "vlan": vlan, "value": value})
    topo = analysis.build_topology(snap)
    for it in list(items):
        why = actions.check_item(dict(it, id="new"), d, topo["uplinks"].get(sw, {}))
        if why:
            ui.warn(f"  Not added: {analysis.describe(it)} - {why}")
            items.remove(it)
    if not items:
        ui.pause()
        return
    for it in items:
        ui.say("  + " + analysis.describe(it))
    if ui.yes("Add these to the apply plan?", True):
        why = ui.ask("Reason (kept with the plan)", "added by hand")
        who = ui.ask("Your name or initials", core.get_home().get("approver", ""))
        core.set_home(approver=who)
        actions.new_plan(site, [dict(it, why=why, finding="manual") for it in items], who, st)
        ui.ok("Added. Use 'Preview' and then 'Apply'.")
    ui.pause()


def save_switch(site):
    if not need_switches(site) or not ensure_creds(site):
        return
    for i, s in enumerate(site.switches, 1):
        ui.say(f"  {i}. {s['name']} ({s['ip']})")
    n = ui.ask_int("Which switch (0 = cancel)", 0, 0, len(site.switches))
    if n == 0:
        return
    s = site.switches[n - 1]
    fam = s.get("family")
    cmd = "save" if fam == "iss" else "write memory"
    ui.warn(f"This makes the switch keep its CURRENT running configuration after a reboot ({cmd}).")
    if not ui.confirm_word("CONFIRM", "Type CONFIRM to save"):
        return
    try:
        cli = site.connect(s)
        if actions.parsers.an210.is_rtk(cli.run("show spanning-tree", timeout=40)):
            cli.close()
            raise RuntimeError(actions.parsers.an210.NO_CHANGES)
        o = cli.run(cmd, timeout=90, answer_confirm="y")
        cli.close()
        with open(site.path("changes", f"{core.stamp()}_{core.safe_name(s['name'])}_save.txt"), "w") as fh:
            fh.write(o)
        ui.ok("Done. Switch said: " + (o.strip()[:200] or "(nothing)"))
    except Exception as e:
        ui.error(f"Failed: {e}")
    ui.pause()


def edit_plan(site):
    plan, pend = _pending(site)
    if not pend:
        ui.say("Nothing approved in the plan.")
        ui.pause()
        return
    for i in pend:
        ui.say(f"  {i['id']}  {i['switch']}: {analysis.describe(i)}")
    a = ui.ask("IDs to remove (like A03,A05) or 'all'", "", allow_blank=True).strip().upper()
    if not a:
        return
    ids = {i["id"] for i in pend} if a == "ALL" else {x.strip() for x in a.split(",")}
    for it in plan["items"]:
        if it["id"] in ids and it.get("status") == "approved":
            it["status"] = "removed"
    actions.save_plan(site, plan)
    ui.ok("Updated.")
    ui.pause()


# ===================================================================== VPN
def vpn_menu(work):
    ui.clear()
    ui.header("VPN CHECK / FIX  (changes this computer only - nothing on the switches)",
              ["Araknis routers' VPN can drop full-size packets, so big transfers stall over the tunnel",
               "(switch backups, web pages, FTP). The fix is a smaller tunnel size (MTU 1200) in the VPN profile."])
    tun = vpn.tunnel_mtus()
    ui.say("")
    ui.info("VPN tunnels connected right now:")
    if not tun:
        ui.say("  none found (not connected, or not detectable on this computer)")
    for iface, mtu, ip in tun:
        line = f"  {iface:<28} MTU {mtu:<6} {ip}"
        araknis_like = ip.startswith("10.8.") or (not ip and re.search(r"openvpn", iface, re.I))
        if not araknis_like:
            ui.say(line + ui.dim("   (doesn't look like an Araknis OpenVPN tunnel - left alone)"))
        elif mtu > vpn.MTU:
            ui.warn(line + f"   <- larger than {vpn.MTU}")
            ui.note(f"      Quick fix until it reconnects (needs admin rights): {vpn.temp_fix_command(iface)}")
        else:
            ui.ok(line + "   OK")
    profs = vpn.find_profiles()
    ui.say("")
    ui.info("OpenVPN profiles found on this computer:")
    if not profs:
        ui.say("  none found in the usual places.")
    for i, p in enumerate(profs, 1):
        state = f"MTU {p['mtu']}" if p["mtu"] else "MTU not set"
        tag = ui.green(" [Araknis]") if p["araknis"] else ""
        done = ui.green("  already fixed") if p["mtu"] and p["mtu"] <= vpn.MTU else ""
        ro = ui.red("  (can't write)") if not p["writable"] else ""
        ui.say(f"  {i:>3}. {p['remote']}:{p['port'] or '?'}{tag}  - {state}{done}{ro}")
        ui.note(f"       {p['where']}: {p['path']}")
    ui.say("")
    todo = [i for i, p in enumerate(profs, 1) if p["araknis"] and not (p["mtu"] and p["mtu"] <= vpn.MTU) and p["writable"]]
    ui.say("Type the numbers of the profiles to fix (for example 3,7), 'araknis' for all Araknis ones"
           f"{' (' + ', '.join(map(str, todo)) + ')' if todo else ''},")
    ui.say("P to give the path of a .ovpn file somewhere else, or press Enter to change nothing.")
    a = ui.ask("Fix", "", allow_blank=True).strip().lower()
    pick = []
    if a == "araknis":
        pick = [profs[i - 1] for i in todo]
    elif a == "p":
        path = os.path.expanduser(ui.ask("Full path of the .ovpn file").strip().strip('"'))
        if os.path.isfile(path):
            pick = [{"path": path, "remote": "", "writable": os.access(path, os.W_OK)}]
        else:
            ui.error("File not found.")
    elif a:
        for tok in re.split(r"[,\s]+", a):
            if tok.isdigit() and 1 <= int(tok) <= len(profs):
                pick.append(profs[int(tok) - 1])
    pick = [p for p in pick if p["writable"]]
    if not pick:
        ui.say("Nothing changed.")
        ui.pause()
        return
    ui.say("")
    for p in pick:
        ui.say(f"  will add 'tun-mtu {vpn.MTU}' and 'mssfix {vpn.MSS}' to: {p['path']}")
    if not ui.yes("Go ahead? (each file is backed up first)", True):
        return
    bdir = os.path.join(work, "vpn-profile-backups")
    for p in pick:
        try:
            bk = vpn.patch_file(p["path"], bdir)
            ui.ok(f"  fixed {os.path.basename(p['path'])}  (backup: {bk})")
        except OSError as e:
            ui.error(f"  couldn't change {p['path']}: {e}")
    ui.say("")
    ui.say(ui.bold("Disconnect the VPN and connect it again for the change to take effect."))
    ui.say("Then come back here: the tunnel should show MTU 1200.")
    ui.say("If you import a new copy of the profile later, run this again for that copy.")
    ui.pause()


# ===================================================================== help
HELP = """HOW TO USE THIS TOOL

BETA: the problem check, the suggested fixes and the apply plan are still being perfected.
Treat findings as pointers, and check the plan and the exact commands (Actions > 2) yourself
before you apply anything. To script the menus from a terminal, see README.txt section 7.

The usual order:
  1. Main menu > 1 Site setup: enter how many switches, their IP addresses and logins,
     then 'Test the logins'. The tool works out which kind of switch each one is.
  2. Main menu > 2 Diagnostics > 1 Back up: reads everything from every switch and saves it.
     Nothing on the switches changes. It then offers the problem check.
  3. Diagnostics > 2, 3, 4: spanning-tree summary, per-port view, problem check.
  4. Diagnostics > 7: a network diagram you can open in a browser and print.
  5. Diagnostics > 9: ARP / broadcast storm check, if devices drop off Wi-Fi or switches flip root.
  6. Diagnostics > 6: monitor mode. Leave it running to catch spanning-tree changes live
     (press Q or Enter to stop it and go back to the menu). Everything it sees is written to the site's 'monitor' folder.
  7. If the check suggests fixes: Diagnostics > 5 lets you approve the ones you want.
     They go into the 'apply plan'.
  8. Main menu > 3 Actions: preview the exact commands, then apply them one switch at a time.
     Nothing is sent until you type CONFIRM, and nothing is saved permanently until you say so.

WHAT IT CAN READ
  * Araknis AN-2xx / AN-3xx / AN-4xx switches (for example AN-310, AN-320, AN-420).
  * Araknis AN-9xx and Netgear M4250 / M4350 (FASTPATH command set).
  * SSH or Telnet must be turned on in the switch (Araknis web page > Settings, or OvrC).
  Older web-only switches can't be read; they show as FAILED with the reason.

THINGS TO KNOW
  * Araknis switches don't show their configuration over the command line, so a backup
    here is everything the switch reports (ports, VLANs, spanning tree, LLDP, logs), not a
    file you can restore. Export a real config backup from each switch's web page before
    making changes.
  * Araknis only applies a new edge (PortFast) setting after the port's link drops and comes
    back: when the device reboots, or if you bounce the port. Bouncing a PoE port reboots
    the device on it.
  * A brand-new or factory-reset Araknis AN-320 has its ports set to 'Admit Only Untagged'.
    Tagged VLAN links then silently drop everything. The check flags this on switch links.
  * Many Araknis switches only log 'Critical' events, so their logs show no spanning-tree
    events. The topology-change counters are the better evidence.
  * Run this on a computer plugged into the network, or connected over VPN. If the backup
    reports 'session stalled' and you're on a VPN, the VPN is probably dropping large
    packets: use Main menu > 7 (VPN check / fix), then reconnect the VPN.

WHERE THINGS ARE SAVED
  Your working folder > sites > <site name>:
    backups/<date>/   everything each switch said, plus parsed data
    reports/          problem checks (.txt) and network diagrams (.html)
    plans/            the apply plan and its history
    changes/          before/after copies and full session logs of every change
    monitor/          monitor-mode logs
  Passwords are only stored if you said yes, in credentials.json in the site folder.
"""


def show_help():
    ui.clear()
    ui.page(HELP, "HELP")


# ===================================================================== main
def main():
    try:
        work = pick_working_folder()
        site = pick_site(work)
        while True:
            k = ui.menu(f"ARAKNIS NETWORK DIAGNOSTIC  v{__version__}", [
                ("1", "Site setup: switches and logins"),
                ("2", "Diagnostics (read-only)"),
                ("3", ui.red("Actions (changes the switches)")),
                ("-", ""),
                ("4", "Open this site's folder"),
                ("5", "Help: how to use this tool"),
                ("6", "Change site or working folder"),
                ("7", "VPN check / fix (this computer - for slow or stalling VPN connections)"),
                ("q", "Quit")], sub=status_lines(site) + [f"Working folder: {work}"],
                banner=TAGLINE if ui.height() >= 34 else None)
            if k == "q":
                break
            if k == "1":
                site_menu(site)
            elif k == "2":
                if need_switches(site):
                    diagnostics_menu(site)
            elif k == "3":
                if need_switches(site):
                    actions_menu(site)
            elif k == "4":
                if not ui.open_path(site.dir):
                    ui.say(site.dir)
                    ui.pause()
            elif k == "5":
                show_help()
            elif k == "6":
                work = pick_working_folder()
                site = pick_site(work)
            elif k == "7":
                vpn_menu(work)
    except KeyboardInterrupt:
        print("\nBye.")
    except SystemExit:
        raise
    except Exception:
        import traceback
        p = os.path.join(core.get_home().get("work") or os.path.expanduser("~"),
                         f"crash_{dt.datetime.now():%Y-%m-%d_%H%M%S}.txt")
        try:
            with open(p, "w") as fh:
                fh.write(f"Araknis Network Diagnostic {__version__}\n")
                traceback.print_exc(file=fh)
        except OSError:
            p = None
        ui.error("\nSomething went wrong and the tool has to stop.")
        if p:
            ui.say(f"The details are saved in: {p}")
            ui.say("Please send that file to whoever gave you this tool.")
        else:
            traceback.print_exc()
        ui.pause("Press Enter to close")
        return
    print("Goodbye.")


if __name__ == "__main__":
    main()
