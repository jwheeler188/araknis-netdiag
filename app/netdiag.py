#!/usr/bin/env python3
"""Start the Araknis Network Diagnostic menu."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.version_info < (3, 8):
    sys.exit("This tool needs Python 3.8 or newer. Run the installer again.")


def selftest():
    """Quick offline check that everything imports and the analysis runs."""
    from netdiag import analysis, actions, app, core, diagram, monitor, parsers, transport, ui  # noqa: F401
    try:
        import paramiko  # noqa: F401
    except Exception as e:  # SSH unavailable, Telnet still works
        print(f"warning: SSH library not available ({e})")
    iss = parsers.parse("iss", {
        "show system information": "Switch Name : AN-320-SW-R-24\nFirmware Version : 1.0.0\nMAC Address : 14:3f:c3:00:00:01\nSystem Uptime : 1 days, 2 hours",
        "show spanning-tree": "Root Id         Priority   32768\n                Address    14:3F:C3:00:00:01\n"
                              "Bridge is executing the rstp compatible Rapid Spanning Tree Protocol\n"
                              "Bridge Id       Priority 32768\n                Address 14:3F:C3:00:00:01\n",
        "show spanning-tree detail": "Number of Topology Changes 40 \nTime since topology Change 30 seconds ago\n\n"
                                     "Port 3 [Gi0/3] is Designated, Forwarding\nAuto-Edge is enabled\nPortFast is disabled, Oper-Edge is disabled\n",
        "show interfaces status": "Gi0/3       connected        Full     1 Gbps      Auto            Auto-MDIX on",
    })
    topo, f = analysis.analyse({"a": dict(iss, name="a", ip="10.0.0.1")})
    assert any(x["fixes"] for x in f), "analysis produced no fixes"
    topo, f = analysis.analyse({"a": dict(iss, name="a", ip="10.0.0.1")}, stamp="2026-01-01_120000")
    tc = [x for x in f if x["last"]]
    assert tc and tc[0]["last"].strftime("%H:%M:%S") == "11:59:30", "last-seen time wrong"
    assert analysis.fmt_last(tc[0])
    html = diagram.build("selftest", {"a": dict(iss, name="a", ip="10.0.0.1")}, topo, f, "now")
    assert "<svg" in html
    # a UniFi gateway named after the site (bridge + router caps) is the router, not an unlisted switch
    udm = dict(iss, name="a", ip="10.0.0.2", lldp=[{"local": "Gi0/1", "chassis": "74:fa:29:00:00:01", "caps": "B,R",
                                                    "remote_port": "eth1", "sysname": "Smith-Residence",
                                                    "mgmt_ip": "10.0.0.1"}])
    t = analysis.build_topology({"a": udm})
    assert t["others"]["a"][0]["kind"] == "router" and not t["unknown_switches"]["a"], "UniFi gateway not recognised"
    # access points and MOTU AVB switches must not be suggested as edge ports; other devices still are
    def edge_ports(sw):
        return [fx["port"] for x in analysis.analyse({"a": sw})[1] for fx in x["fixes"] if fx["op"] == "edge_on"]
    assert edge_ports(dict(iss, name="a", ip="10.0.0.1")) == ["Gi0/3"], "plain device not suggested as edge"
    ap = dict(iss, name="a", ip="10.0.0.1", lldp=[{"local": "Gi0/3", "chassis": "14:3f:c3:00:00:02", "caps": "B,W,R,S",
                                                   "remote_port": "eth0", "sysname": "AN-820-AP-I", "mgmt_ip": ""}])
    assert edge_ports(ap) == [], "access point suggested as edge"
    for fam, cmd, line, port in (
            ("iss", "show mac-address-table", "1       00:01:F2:00:00:01   Learnt                       Gi0/3", "Gi0/3"),
            ("fastpath", "show mac-addr-table", "1       00:01:F2:00:00:01  1/0/3                 3        Learned", "1/0/3")):
        assert parsers.parse(fam, {cmd: line})["ports"][port]["motu"], "MOTU MAC not recognised"
    motu = dict(iss, name="a", ip="10.0.0.1", ports={"Gi0/3": dict(iss["ports"]["Gi0/3"], motu=True)})
    assert edge_ports(motu) == [], "MOTU switch suggested as edge"
    # AN-210 / AN-310: their own command set, ports named gi1, and never changed by this tool
    stp = ("Spanning tree enabled mode RSTP\n  Root ID    Priority    4096\n             Address     14:3f:c3:00:00:01\n"
           "             Port        gi1\n  Bridge ID  Priority    32768\n             Address     14:3f:c3:00:00:09\n"
           "  Number of topology changes 3 last change occurred 65:29:51 ago\n"
           "  Name     State   Prio.Nbr   Cost    Sts   Role EdgePort       Type\n"
           "     gi1  enabled   128.1     20000   Frw   Root      Yes P2P (RSTP)\n"
           "     gi2  enabled   128.2     20000   Frw   Desg      Yes P2P (RSTP)\n")
    assert transport.classify(stp) == "rtk", "AN-210/310 not recognised"
    r = parsers.parse("rtk", {"show spanning-tree": stp, "show mac address-table":
                              "    1 | 00:01:F2:00:00:01 |      Dynamic      | gi2 \n"})
    assert r["stp"]["tc_count"] == 3 and r["stp"]["tc_since_s"] == 235791 and r["stp"]["root_port"] == "gi1"
    assert r["ports"]["gi2"]["stp_state"] == "Forwarding" and r["ports"]["gi2"]["motu"]
    for it in ({"op": "stp_priority", "value": 4096}, {"op": "edge_on", "port": "gi2"}):
        assert actions.check_item(it, r, {}) == parsers.an210.NO_CHANGES, "AN-210/310 change not blocked"
    try:
        actions.commands_for("rtk", [{"op": "stp_priority", "value": 4096}])
    except ValueError:
        pass
    else:
        raise AssertionError("built change commands for an AN-210/310")
    lines, save = actions.commands_for("iss", [{"op": "edge_on", "port": "Gi0/3"}])
    assert "spanning-tree portfast" in lines
    link = [{"op": "switch_link", "port": "Gi0/1"}]
    assert "no spanning-tree auto-edge" in actions.commands_for("iss", link)[0]
    assert "no spanning-tree auto-edge" in actions.commands_for("fastpath", [dict(link[0], port="1/0/1")])[0]
    assert not actions.verify(link[0], {"ports": {"Gi0/1": {"edge_cfg": False, "auto_edge": True}}})[0]
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        sys.exit(0)
    from netdiag.app import main
    main()
