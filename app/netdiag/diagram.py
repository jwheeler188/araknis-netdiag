"""Build a self-contained HTML network diagram (opens in any web browser)."""
import datetime as dt
import html


from .analysis import fmt_dur, describe, fmt_last, SEV_ORDER
from .monitor import event_kind
from .parsers import port_key

E = html.escape

CSS = """
:root{--bg:#f6f7f9;--panel:#fff;--fg:#1b1f24;--muted:#5b6570;--line:#d5dbe1;--box:#eef2f6;--edge:#7b8a97;
--root:#0b6e4f;--link:#3b6ea5;--bad:#c0392b;--warn:#d4880f;--info:#5b6570;--ap:#7a4fb3;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#14171a;--panel:#1d2126;--fg:#e8ecef;--muted:#9aa5af;--line:#343b42;
--box:#262c33;--edge:#6b7a87;--root:#38b48b;--link:#6fa3d8;--bad:#ef6b5b;--warn:#f0a83a;--info:#9aa5af;--ap:#b08be0;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
.wrap{max-width:1400px;margin:0 auto;padding:24px;display:grid;gap:18px}
h1{margin:0;font-size:1.6rem}h2{margin:0 0 8px;font-size:1.1rem}.sub{color:var(--muted)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.diagram{overflow:auto}.diagram svg{display:block;min-width:900px;width:100%;height:auto}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{text-align:left;padding:4px 10px 4px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600}.tbl{overflow-x:auto}
.sev{font-weight:700;font-size:11px;padding:1px 6px;border-radius:4px;color:#fff;white-space:nowrap}
.HIGH{background:var(--bad)}.MEDIUM{background:var(--warn)}.LOW{background:#4f7fae}.INFO{background:var(--info)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(520px,1fr));gap:18px}
.legend{display:flex;gap:18px;flex-wrap:wrap;color:var(--muted);font-size:12.5px}.legend span{display:inline-flex;gap:6px;align-items:center}
.sw{display:inline-block;width:22px;height:0;border-top:3px solid var(--link)}.sw.blk{border-top:3px dashed var(--bad)}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block}
.muted{color:var(--muted)}.k-root,.k-down{color:var(--bad);font-weight:600}.k-tc{color:var(--warn);font-weight:600}
.k-rootport{color:var(--warn)}.k-up{color:var(--root)}tr.burst td{border-bottom:0;padding-top:12px;font-weight:700}
.tl svg{display:block;width:100%;height:auto;min-width:700px}.up{color:var(--root);font-weight:600}.down{color:var(--muted)}
@page{size:letter landscape;margin:0.4in}
@media print{:root{--bg:#fff;--panel:#fff;--fg:#111;--muted:#444;--line:#c9d1d6;--box:#f1f4f6;color-scheme:light}
body{font-size:11px;-webkit-print-color-adjust:exact;print-color-adjust:exact}.wrap{max-width:none;padding:0}
.diagram{overflow:visible;break-after:page}.diagram svg{min-width:0;max-height:5.6in}h1{font-size:1.25rem}
.grid{grid-template-columns:1fr 1fr}.card{break-inside:avoid}table{font-size:9.5px}}
"""


def _w(x):
    return f"{x:.1f} W" if isinstance(x, (int, float)) else ""


def _ap_rows(n):
    return 1 if n <= 2 else 2



def _cpu_line(c):
    if not c or c.get("pct") is None:
        return ""
    bits = [f"Processor {c['pct']:.0f}% ({c.get('window')})"]
    if c.get("pct_5s") is not None:
        bits.append(f"5 s {c['pct_5s']:.0f}%, 1 min {c['pct_60s']:.0f}%")
    if c.get("readings"):
        bits.append("readings " + ", ".join(f"{x:.0f}%" for x in c["readings"]))
    if c.get("top"):
        bits.append("busiest: " + ", ".join(f"{t} {p:.0f}%" for t, p in c["top"]))
    if c.get("mem_pct") is not None:
        bits.append(f"memory {c['mem_pct']:.0f}% used")
    return f'<p class="muted">{E(" · ".join(bits))}</p>'


def _cl_cell(a):
    c = a.get("clients")
    if not c:
        return "not read" if a.get("clients_error") else ""
    bands = ", ".join(f"{b.replace('GHZ', '')} GHz {n}" for b, n in sorted(c.get("by_band", {}).items()))
    return f"{c['count']} ({bands})" + (f" · {c['weak']} weak" if c.get("weak") else "")


def _clients_card(aps, snap, topo):
    """Site-wide device count: Wi-Fi clients by SSID (from the APs) + wired devices (switch MAC tables)."""
    tot, ssid, band, weak = 0, {}, {}, []
    for a in aps.values():
        c = a.get("clients") or {}
        tot += c.get("count") or 0
        for k, v in (c.get("by_ssid") or {}).items():
            ssid[k] = ssid.get(k, 0) + v
        for k, v in (c.get("by_band") or {}).items():
            band[k] = band.get(k, 0) + v
        weak += [dict(w, ap=a["name"]) for w in c.get("weakest") or []]
    if not tot:
        return ""
    wired = 0
    for n, d in snap.items():
        skip = set(topo["uplinks"].get(n, {})) | {o["local"] for o in topo["others"].get(n, [])
                                                  if o.get("kind") in ("ap", "router")}
        wired += sum((p.get("macs") or 0) for pn, p in d.get("ports", {}).items() if pn not in skip)
    rows = "".join(f"<tr><td>{E(k or '(hidden)')}</td><td>{v}</td></tr>" for k, v in sorted(ssid.items(), key=lambda x: -x[1]))
    wk = "".join(f"<tr><td>{E(w['name'] or '?')}</td><td>{E(w['mac'])}</td><td>{E(w['ap'])}</td><td>{w['signal']} dBm</td></tr>"
                 for w in sorted(weak, key=lambda w: w["signal"])[:10])
    bands = " · ".join(f"{b.replace('GHZ', '')} GHz: {n}" for b, n in sorted(band.items()))
    return (f'<section class="card"><h2>Devices</h2><p><b>{tot}</b> Wi-Fi clients ({E(bands)}) and about <b>{wired}</b> '
            f'wired devices (MAC addresses on switch ports that aren\'t switch, AP or router links).</p>'
            f'<p class="muted">Wi-Fi clients are read from each AP\'s client list at backup time. Signal: -30 to -60 dBm good, '
            f'-60 to -70 fair, below -75 weak.</p>'
            f'<div class="tbl"><table><tr><th>SSID</th><th>Clients</th></tr>{rows}</table></div>'
            + (f'<h3>Weakest Wi-Fi clients</h3><div class="tbl"><table><tr><th>Device</th><th>MAC</th><th>AP</th>'
               f'<th>Signal</th></tr>{wk}</table></div>' if wk else "")
            + '</section>')

def build(site_name, snap, topo, findings, backup_stamp, unreachable=None, monitor=None, aps=None):
    unreachable = unreachable or {}
    aps = aps or {}
    aps_by_sw = {}
    for a in aps.values():
        if a.get("switch") in snap:
            aps_by_sw.setdefault(a["switch"], []).append(a)
    for lst in aps_by_sw.values():
        lst.sort(key=lambda a: port_key(a.get("port") or ""))
    AW, AH, AGX, AGY, AOFF = 226, 76, 10, 8, 34
    sessions, events = monitor or ([], [])
    mon_count = {}
    for ts, sw, what in events:
        k = event_kind(what)
        mon_count.setdefault(sw, {}).setdefault(k, 0)
        mon_count[sw][k] += 1
    W, H, GX, GY = 270, 118, 46, 150
    root = next((n for n, d in snap.items() if d.get("stp", {}).get("is_root")), None)
    routers = [o for o in topo["others"].get(root, []) if o["kind"] == "router"] if root else []
    TOP = 150 if routers else 40
    levels = {}
    for n in snap:
        levels.setdefault(topo["level"].get(n, 0), []).append(n)
    # order each level under its parent
    xpos, ypos = {}, {}
    parent = {}
    for l in topo["links"]:
        a, b = l["a"], l["b"]
        la, lb = topo["level"].get(a, 0), topo["level"].get(b, 0)
        if la < lb:
            parent.setdefault(b, a)
        elif lb < la:
            parent.setdefault(a, b)
    # each switch takes a slot: its box, plus a grid of its APs to the right
    slotw, sloth, apgrid = {}, {}, {}
    for n in snap:
        k = len(aps_by_sw.get(n, []))
        rows = _ap_rows(k) if k else 0
        cols = -(-k // rows) if k else 0
        apgrid[n] = (rows, cols)
        slotw[n] = W + (AOFF + cols * (AW + AGX) - AGX if k else 0)
        sloth[n] = max(H, rows * (AH + AGY) - AGY) if k else H
    totals = {lv: sum(slotw[n] for n in row) + GX * (len(row) - 1) for lv, row in levels.items()}
    width = max(max(totals.values(), default=W) + 2 * GX, 900)
    y = TOP
    for lv in sorted(levels):
        row = levels[lv]
        row.sort(key=lambda n: (xpos.get(parent.get(n), 0), n))
        x = (width - totals[lv]) / 2
        for n in row:
            xpos[n] = x + W / 2
            ypos[n] = y
            x += slotw[n] + GX
        y += max(sloth[n] for n in row) + GY
    height = y - GY + 50

    # spread each switch's downward links along its bottom edge so labels don't pile up
    down = {}
    for i, l in enumerate(topo["links"]):
        a, b = l["a"], l["b"]
        if a in ypos and b in ypos and ypos[a] != ypos[b]:
            top, bot = (a, b) if ypos[a] < ypos[b] else (b, a)
            down.setdefault(top, []).append((xpos[bot], i))
    anchor = {}
    for top, lst in down.items():
        lst.sort()
        for j, (_, i) in enumerate(lst):
            anchor[(i, top)] = xpos[top] - W / 2 + W * (j + 1) / (len(lst) + 1)

    issues_by_port = {}
    for f in findings:
        if f["severity"] in ("HIGH", "MEDIUM") and f.get("port"):
            issues_by_port[(f["switch"], f["port"])] = f["severity"]

    svg = [f'<svg viewBox="0 0 {width:.0f} {height:.0f}" xmlns="http://www.w3.org/2000/svg" '
           f'font-family="-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">']
    # links
    for li, l in enumerate(topo["links"]):
        a, b = l["a"], l["b"]
        if a not in xpos or b not in xpos:
            continue
        ax, ay, bx, by = xpos[a], ypos[a], xpos[b], ypos[b]
        if ay < by:
            ax = anchor.get((li, a), ax)
            ay, by = ay + H, by
        elif by < ay:
            bx = anchor.get((li, b), bx)
            by, ay = by + H, ay
        else:
            ay = by = ay + H / 2
            ax, bx = (ax + W / 2, bx - W / 2) if ax < bx else (ax - W / 2, bx + W / 2)
        pa = snap[a]["ports"].get(l["a_port"], {})
        pb = snap[b]["ports"].get(l["b_port"], {})
        blocked = any(p.get("stp_state", "").lower() in ("discarding", "blocking") for p in (pa, pb))
        bad = issues_by_port.get((a, l["a_port"])) or issues_by_port.get((b, l["b_port"]))
        col = "var(--bad)" if (blocked or bad == "HIGH") else ("var(--warn)" if bad else "var(--link)")
        dash = ' stroke-dasharray="7 5"' if blocked else ""
        svg.append(f'<line x1="{ax:.0f}" y1="{ay:.0f}" x2="{bx:.0f}" y2="{by:.0f}" stroke="{col}" stroke-width="3"{dash}/>')
        for (px, py, label) in ((ax + (bx - ax) * 0.16, ay + (by - ay) * 0.16, l["a_port"]),
                                (ax + (bx - ax) * 0.84, ay + (by - ay) * 0.84, l["b_port"])):
            w = 9 + 7.2 * len(label)
            svg.append(f'<rect x="{px - w / 2:.0f}" y="{py - 10:.0f}" width="{w:.0f}" height="20" rx="4" '
                       f'fill="var(--panel)" stroke="{col}"/>'
                       f'<text x="{px:.0f}" y="{py + 4:.0f}" font-size="12" text-anchor="middle" fill="var(--fg)">{E(label)}</text>')
        tags = sorted(set(pa.get("tagged", [])) | set(pb.get("tagged", [])))
        speed = pa.get("speed") or pb.get("speed") or ""
        mid = f"{speed}" + (f" · VLAN {','.join(map(str, tags))} tagged" if tags else "") + (" · BLOCKED" if blocked else "")
        if mid.strip():
            mx, my = (ax + bx) / 2, (ay + by) / 2
            if bx < ax and ay != by:      # line runs down-left: put the label on its left
                mx -= 16 + 6.3 * len(mid)
            w = 10 + 6.3 * len(mid)
            svg.append(f'<rect x="{mx + 8:.0f}" y="{my - 9:.0f}" width="{w:.0f}" height="18" rx="4" fill="var(--bg)" opacity="0.92"/>'
                       f'<text x="{mx + 13:.0f}" y="{my + 4:.0f}" font-size="11" fill="var(--muted)">{E(mid)}</text>')
    # the router above the root switch, if the root switch sees it over LLDP
    if routers:
        r = routers[0]
        rx, ry = xpos[root], 40
        rw = 230
        rp = snap[root]["ports"].get(r["local"], {})
        svg.append(f'<line x1="{rx:.0f}" y1="{ry + 56:.0f}" x2="{rx:.0f}" y2="{TOP:.0f}" stroke="var(--link)" stroke-width="3"/>')
        svg.append(f'<rect x="{rx - rw / 2:.0f}" y="{ry:.0f}" width="{rw}" height="56" rx="10" fill="var(--panel)" stroke="var(--edge)" stroke-dasharray="4 3"/>'
                   f'<text x="{rx:.0f}" y="{ry + 23:.0f}" font-size="14" font-weight="700" text-anchor="middle" fill="var(--fg)">'
                   f'Router: {E(r.get("sysname") or r["chassis"])}</text>'
                   f'<text x="{rx:.0f}" y="{ry + 42:.0f}" font-size="12" text-anchor="middle" fill="var(--muted)">'
                   f'{E(r.get("mgmt_ip") or "")}{" · " if r.get("mgmt_ip") else ""}not checked by this tool</text>')
        lab = r["local"]
        w = 9 + 7.2 * len(lab)
        py = TOP - 22
        svg.append(f'<rect x="{rx - w / 2:.0f}" y="{py - 10:.0f}" width="{w:.0f}" height="20" rx="4" fill="var(--panel)" stroke="var(--link)"/>'
                   f'<text x="{rx:.0f}" y="{py + 4:.0f}" font-size="12" text-anchor="middle" fill="var(--fg)">{E(lab)}</text>')
        if rp.get("speed"):
            svg.append(f'<text x="{rx + w / 2 + 8:.0f}" y="{py + 4:.0f}" font-size="11" fill="var(--muted)">{E(rp["speed"])}</text>')

    # switch boxes
    for n, d in snap.items():
        x, y = xpos[n] - W / 2, ypos[n]
        stp = d.get("stp", {})
        is_root = stp.get("is_root")
        stroke = "var(--root)" if is_root else "var(--edge)"
        sev = min((SEV_ORDER[f["severity"]] for f in findings if f["switch"] == n), default=9)
        if sev == 0:
            stroke = "var(--bad)"
        svg.append(f'<rect x="{x:.0f}" y="{y:.0f}" width="{W}" height="{H}" rx="10" fill="var(--box)" '
                   f'stroke="{stroke}" stroke-width="{3 if is_root or sev == 0 else 1.6}"/>')
        svg.append(f'<text x="{x + 12:.0f}" y="{y + 22:.0f}" font-size="15" font-weight="700" fill="var(--fg)">{E(n)}</text>')
        if is_root:
            svg.append(f'<rect x="{x + W - 62:.0f}" y="{y + 8:.0f}" width="52" height="20" rx="5" fill="var(--root)"/>'
                       f'<text x="{x + W - 36:.0f}" y="{y + 22:.0f}" font-size="11.5" font-weight="700" fill="#fff" text-anchor="middle">ROOT</text>')
        svg.append(f'<text x="{x + 12:.0f}" y="{y + 41:.0f}" font-size="12" fill="var(--muted)">{E(d.get("ip", ""))} · {E(d.get("model") or "")}</text>')
        tc = stp.get("tc_count")
        line3 = f"priority {stp.get('bridge_prio', '?')} · topology changes {tc if tc is not None else '?'}"
        svg.append(f'<text x="{x + 12:.0f}" y="{y + 59:.0f}" font-size="12" fill="var(--fg)">{E(line3)}</text>')
        line4 = f"last change {fmt_dur(stp.get('tc_since_s'))} ago" + ("" if is_root else f" · root port {stp.get('root_port') or '?'}")
        svg.append(f'<text x="{x + 12:.0f}" y="{y + 76:.0f}" font-size="12" fill="var(--muted)">{E(line4)}</text>')
        ports = d.get("ports", {})
        upn = sum(1 for p in ports.values() if p.get("link"))
        lldp_aps = [o for o in topo["others"].get(n, []) if o["kind"] == "ap"]
        other = [o for o in topo["others"].get(n, []) if o["kind"] != "ap"]
        poe = d.get("poe") or {}
        line5 = f"{upn} ports up · {len(lldp_aps)} AP{'s' if len(lldp_aps) != 1 else ''}" + (f" · {len(other)} other" if other else "") \
            + (f" · PoE {poe['used_w']:.0f} W" if poe.get("used_w") is not None else "") \
            + (f" · CPU {(d.get('cpu') or {})['pct']:.0f}%" if (d.get("cpu") or {}).get("pct") is not None else "")
        svg.append(f'<text x="{x + 12:.0f}" y="{y + 94:.0f}" font-size="12" fill="var(--ap)">{E(line5)}</text>')
        mc = mon_count.get(n, {})
        if mc:
            bits = []
            if mc.get("root"):
                bits.append(f"{mc['root']} root chg")
            if mc.get("tc"):
                bits.append(f"{mc['tc']} TC")
            if mc.get("down"):
                bits.append(f"{mc['down']} no answer")
            if bits:
                colr = "var(--bad)" if (mc.get("root") or mc.get("down")) else "var(--warn)"
                svg.append(f'<text x="{x + W - 12:.0f}" y="{y + 110:.0f}" font-size="11.5" font-weight="700" '
                           f'text-anchor="end" fill="{colr}">live: {E(" · ".join(bits))}</text>')
        nbad = sum(1 for f in findings if f["switch"] == n and f["severity"] in ("HIGH", "MEDIUM"))
        if nbad:
            svg.append(f'<text x="{x + 12:.0f}" y="{y + 110:.0f}" font-size="11.5" font-weight="700" '
                       f'fill="var(--bad)">{nbad} issue{"s" if nbad > 1 else ""} flagged</text>')
    # access points: a grid to the right of their switch
    for n, lst in aps_by_sw.items():
        rows, cols = apgrid[n]
        gx0 = xpos[n] + W / 2 + AOFF
        gy0 = ypos[n]
        my = ypos[n] + H / 2
        svg.append(f'<line x1="{xpos[n] + W / 2:.0f}" y1="{my:.0f}" x2="{gx0 - 6:.0f}" y2="{my:.0f}" stroke="var(--ap)" stroke-width="2"/>'
                   f'<line x1="{gx0 - 6:.0f}" y1="{gy0 + AH / 2:.0f}" x2="{gx0 - 6:.0f}" y2="{gy0 + (rows - 1) * (AH + AGY) + AH / 2:.0f}" stroke="var(--ap)" stroke-width="2"/>')
        for i, a in enumerate(lst):
            r, c = i // cols, i % cols
            ax, ay = gx0 + c * (AW + AGX), gy0 + r * (AH + AGY)
            p = snap[n]["ports"].get(a.get("port") or "", {})
            bad = issues_by_port.get((n, a.get("port")))
            stroke = "var(--bad)" if bad == "HIGH" else ("var(--warn)" if bad else "var(--ap)")
            l2 = " · ".join(x for x in (a.get("ip"), a.get("model"), f"fw {a['firmware']}" if a.get("firmware") else "") if x)
            l3 = " · ".join(x for x in (a.get("port"), p.get("speed"), (_w(p.get("poe_w")) + " PoE") if p.get("poe_w") is not None else "",
                                        f"{p['link_downs']} link drops" if p.get("link_downs") else "") if x)
            ch = a.get("channels") or {}
            e = a.get("eth") or {}
            cl = a.get("clients") or {}
            l4 = " · ".join(x for x in (f"{cl['count']} clients" if cl.get("count") is not None else "",
                                        f"up {a['uptime']}" if a.get("uptime") else "",
                                        "ch " + "/".join(str(ch[b]) for b in ("2.4G", "5G", "6G") if b in ch) if ch else "",
                                        f"{e.get('rx_err', 0) + e.get('tx_err', 0)} eth err" if e else "") if x)
            svg.append(f'<rect x="{ax:.0f}" y="{ay:.0f}" width="{AW}" height="{AH}" rx="8" fill="var(--panel)" stroke="{stroke}" stroke-width="1.6"/>'
                       f'<text x="{ax + 9:.0f}" y="{ay + 17:.0f}" font-size="12.5" font-weight="700" fill="var(--fg)">{E(a["name"])}</text>'
                       f'<text x="{ax + 9:.0f}" y="{ay + 34:.0f}" font-size="10.5" fill="var(--muted)">{E(l2)}</text>'
                       f'<text x="{ax + 9:.0f}" y="{ay + 50:.0f}" font-size="10.5" fill="var(--fg)">{E(l3)}</text>'
                       f'<text x="{ax + 9:.0f}" y="{ay + 66:.0f}" font-size="10.5" fill="var(--ap)">{E(l4)}</text>')
    svg.append("</svg>")

    # ---------------------------------------------------------------- tables
    ap_rows = ""
    for a in sorted(aps.values(), key=lambda a: (a.get("switch") or "", port_key(a.get("port") or ""))):
        p = snap.get(a.get("switch"), {}).get("ports", {}).get(a.get("port") or "", {})
        e = a.get("eth") or {}
        ch = a.get("channels") or {}
        ap_rows += (f'<tr><td><b>{E(a["name"])}</b></td><td>{E(a.get("ip") or "")}</td><td>{E(a.get("model") or "")}</td>'
                    f'<td>{E(a.get("firmware") or "")}</td><td>{E((a.get("switch") or "?") + " " + (a.get("port") or ""))}</td>'
                    f'<td>{E(p.get("speed") or "")}</td><td>{E(_w(p.get("poe_w")))}</td>'
                    f'<td>{E(str(p.get("link_downs", "")))}</td><td>{E(a.get("uptime") or "")}</td>'
                    f'<td>{E(" / ".join(f"{b}: {ch[b]}" for b in ("2.4G", "5G", "6G") if b in ch))}</td>'
                    f'<td>{E(str(e.get("rx_err", 0) + e.get("tx_err", 0)) if e else "")}</td>'
                    f'<td>{E(_cl_cell(a))}</td></tr>')
    ap_html = (f'<section class="card"><h2>Access points</h2><p class="muted">Read from each AP over SSH (status pages only). '
               f'Link speed, PoE and link drops come from the switch port it is plugged into; the AP reports uptime in whole days.</p>'
               f'<div class="tbl"><table><tr><th>AP</th><th>IP</th><th>Model</th><th>Firmware</th><th>Switch port</th><th>Link</th>'
               f'<th>PoE</th><th>Link drops</th><th>Uptime</th><th>Channels</th><th>Eth errors</th><th>Wi-Fi clients</th></tr>{ap_rows}</table></div></section>'
               + _clients_card(aps, snap, topo)
               if ap_rows else "")
    sevc = {s: sum(1 for f in findings if f["severity"] == s) for s in SEV_ORDER}
    frows = "".join(
        f'<tr><td><span class="sev {f["severity"]}">{f["severity"]}</span></td><td>{E(f["id"])}</td>'
        f'<td>{E(f["switch"] or "network")}</td><td>{E(f["port"] or "")}</td>'
        f'<td class="{"" if f.get("last") else "muted"}" style="white-space:nowrap">{E(fmt_last(f)).replace(" (", "<br>(", 1)}</td>'
        f'<td><b>{E(f["title"])}</b><br>'
        f'<span class="muted">{E(f["detail"])}</span>'
        + ("".join(f'<br>Suggested fix: {E(describe(x))}' for x in f["fixes"])) + "</td></tr>"
        for f in findings)
    link_rows = "".join(
        f'<tr><td>{E(l["a"])} {E(l["a_port"])}</td><td>{E(l["b"])} {E(l["b_port"])}</td>'
        f'<td>{E(snap[l["a"]]["ports"].get(l["a_port"], {}).get("speed", ""))}</td>'
        f'<td>{E(_vl(snap[l["a"]]["ports"].get(l["a_port"], {})))}</td>'
        f'<td>{E(_vl(snap[l["b"]]["ports"].get(l["b_port"], {})))}</td></tr>'
        for l in topo["links"])
    sw_cards = []
    for n, d in snap.items():
        nb = {o["local"]: o for o in topo["others"].get(n, [])}
        up = topo["uplinks"].get(n, {})
        rows = []
        for pn in sorted(d.get("ports", {}), key=port_key):
            p = d["ports"][pn]
            if not p.get("link") and not p.get("tagged"):
                continue
            neigh = ""
            if pn in up:
                neigh = f"switch: {up[pn][0]} {up[pn][1]}"
            elif pn in nb:
                o = nb[pn]
                neigh = f"{'AP' if o['kind'] == 'ap' else o['kind']}: {o.get('sysname') or o['chassis']}" + (f" ({o['mgmt_ip']})" if o.get("mgmt_ip") else "")
            elif p.get("macs"):
                neigh = f"{p['macs']} MAC{'s' if p['macs'] != 1 else ''}"
            edge = "yes" if p.get("edge_cfg") else ("no" if p.get("edge_cfg") is False else "?")
            if p.get("edge_cfg") and p.get("oper_edge") is False and p.get("link"):
                edge = "set, not active"
            if d.get("family") == "rtk" and p.get("oper_edge") is not None:
                edge = "active" if p["oper_edge"] else "no"
            flag = issues_by_port.get((n, pn))
            rows.append(
                f'<tr><td>{"<b>" if flag else ""}{E(pn)}{"</b>" if flag else ""}</td>'
                f'<td class="{"up" if p.get("link") else "down"}">{E(p.get("speed") or ("up" if p.get("link") else "down"))}</td>'
                f'<td>{E(p.get("stp_role", ""))} {E(p.get("stp_state", ""))}</td><td>{E(edge)}</td>'
                f'<td>{E(str(p.get("pvid") or ""))}</td><td>{E(_vl(p))}</td><td>{E(_w(p.get("poe_w")) if p.get("poe_w") else "")}</td><td>{E(neigh)}</td>'
                + (f'<td><span class="sev {flag}">{flag}</span></td>' if flag else "<td></td>") + "</tr>")
        notes = "".join(f'<p class="muted">{E(x)}</p>' for x in d.get("notes", []))
        stp = d.get("stp", {})
        sw_cards.append(
            f'<section class="card"><h2>{E(n)} <span class="muted">{E(d.get("ip", ""))} · {E(d.get("model") or "")} · fw {E(d.get("firmware") or "?")}</span></h2>'
            f'<p class="muted">Spanning tree {E(stp.get("mode") or "")}, priority {stp.get("bridge_prio", "?")}, '
            f'{"ROOT" if stp.get("is_root") else "root port " + E(stp.get("root_port") or "?")}, '
            f'{stp.get("tc_count", "?")} topology changes, last {fmt_dur(stp.get("tc_since_s"))} ago.</p>'
            f'{_cpu_line(d.get("cpu"))}{notes}'
            f'<div class="tbl"><table><tr><th>Port</th><th>Link</th><th>STP</th><th>Edge</th><th>PVID</th>'
            f'<th>VLANs</th><th>PoE</th><th>Connected to</th><th></th></tr>{"".join(rows)}</table></div></section>')
    mon_html = _monitor_section(list(snap), sessions, events)
    unr = "".join(f"<li><b>{E(k)}</b>: {E(v)}</li>" for k, v in unreachable.items())
    now = dt.datetime.now().strftime("%b %d, %Y %H:%M")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{E(site_name)} network map</title>
<style>{CSS}</style></head><body><div class="wrap">
<header><h1>{E(site_name)} network map</h1>
<div class="sub">Built from the switches' own LLDP, spanning-tree and VLAN tables (backup {E(backup_stamp)}), generated {now}.
Switches in your list are drawn with the access points they power (APs read over SSH); other devices are listed in the port tables.</div></header>
{f'<section class="card"><h2>Switches that could not be read</h2><ul>{unr}</ul></section>' if unr else ''}
<section class="card diagram">{''.join(svg)}
<div class="legend"><span><i class="sw"></i>switch link (ports at each end)</span><span><i class="sw blk"></i>blocked by spanning tree / problem</span>
<span><i class="dot" style="background:var(--root)"></i>root switch</span><span><i class="dot" style="background:var(--bad)"></i>switch with a HIGH finding</span>
<span><i class="dot" style="background:var(--ap)"></i>access point (port · link · PoE · uptime · channels)</span></div></section>
{mon_html}
{ap_html}
<section class="card"><h2>Findings: {sevc['HIGH']} high, {sevc['MEDIUM']} medium, {sevc['LOW']} low, {sevc['INFO']} info</h2>
<div class="tbl"><table><tr><th>Severity</th><th>ID</th><th>Switch</th><th>Port</th><th>Last seen</th><th>What</th></tr>{frows or '<tr><td colspan=6>No problems found.</td></tr>'}</table></div></section>
<section class="card"><h2>Switch-to-switch links</h2><div class="tbl"><table><tr><th>End A</th><th>End B</th><th>Speed</th><th>VLANs at A</th><th>VLANs at B</th></tr>{link_rows}</table></div></section>
<div class="grid">{''.join(sw_cards)}</div>
</div></body></html>"""


def _vl(p):
    u = ",".join(map(str, p.get("untagged", [])))
    t = ",".join(map(str, p.get("tagged", [])))
    return (f"{u} untagged" if u else "") + (" · " if u and t else "") + (f"{t} tagged" if t else "")


def _dt(ts):
    return dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")


KCOL = {"root": "var(--bad)", "down": "var(--bad)", "tc": "var(--warn)", "rootport": "var(--warn)",
        "up": "var(--root)", "other": "var(--muted)"}


def _timeline(switches, sess, evs):
    """One row per switch across one monitor run; a dot per event."""
    t0, t1 = _dt(sess["start"]), _dt(sess["end"])
    span = max((t1 - t0).total_seconds(), 60)
    rows = sorted(set(switches) | {e[1] for e in evs}, key=lambda n: (n not in switches, switches.index(n) if n in switches else 0))
    LW, PW, RH = 170, 900, 22
    h = 30 + RH * len(rows)
    out = [f'<svg viewBox="0 0 {LW + PW + 20} {h}" xmlns="http://www.w3.org/2000/svg" font-size="11.5" '
           f'font-family="-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">']
    for i in range(5):
        x = LW + PW * i / 4
        tt = t0 + dt.timedelta(seconds=span * i / 4)
        out.append(f'<line x1="{x:.0f}" y1="14" x2="{x:.0f}" y2="{h - 4}" stroke="var(--line)"/>'
                   f'<text x="{x:.0f}" y="11" text-anchor="{"end" if i == 4 else "middle"}" fill="var(--muted)">{tt:%H:%M:%S}</text>')
    for r, n in enumerate(rows):
        y = 30 + r * RH
        out.append(f'<text x="{LW - 10}" y="{y + 4}" text-anchor="end" fill="var(--fg)">{E(n)}</text>'
                   f'<line x1="{LW}" y1="{y}" x2="{LW + PW}" y2="{y}" stroke="var(--line)" stroke-dasharray="2 3"/>')
        for ts, sw, what in evs:
            if sw != n:
                continue
            x = LW + PW * min(max((_dt(ts) - t0).total_seconds() / span, 0), 1)
            k = event_kind(what)
            out.append(f'<circle cx="{x:.1f}" cy="{y}" r="{6 if k in ("root", "down") else 5}" fill="{KCOL[k]}">'
                       f'<title>{E(ts)}  {E(sw)}: {E(what)}</title></circle>')
    out.append("</svg>")
    return "".join(out)


def _monitor_section(switches, sessions, events):
    if not sessions and not events:
        return ('<section class="card"><h2>Live monitor</h2><p class="muted">Monitor mode has not been run for this site. '
                'Diagnostics &gt; 6 watches spanning tree live; its events appear here the next time you build the map.</p></section>')
    watched = 0.0
    for s in sessions:
        try:
            watched += (_dt(s["end"]) - _dt(s["start"])).total_seconds()
        except ValueError:
            pass
    # per-switch counts
    cnt = {}
    for ts, sw, what in events:
        c = cnt.setdefault(sw, {"root": 0, "rootport": 0, "tc": 0, "down": 0, "last": ts})
        k = event_kind(what)
        if k in c:
            c[k] += 1
        c["last"] = max(c["last"], ts)
    crow = "".join(
        f'<tr><td>{E(n)}</td><td class="{"k-root" if c["root"] else ""}">{c["root"]}</td>'
        f'<td class="{"k-rootport" if c["rootport"] else ""}">{c["rootport"]}</td>'
        f'<td class="{"k-tc" if c["tc"] else ""}">{c["tc"]}</td><td class="{"k-down" if c["down"] else ""}">{c["down"]}</td>'
        f'<td>{E(c["last"])}</td></tr>'
        for n, c in sorted(cnt.items(), key=lambda kv: (kv[0] not in switches, switches.index(kv[0]) if kv[0] in switches else 0)))
    # runs, newest first, with a timeline for each run that saw something
    srows, tls = [], []
    for s in reversed(sessions):
        evs = [e for e in events if s["start"] <= e[0] <= s["end"]]
        try:
            dur = fmt_dur((_dt(s["end"]) - _dt(s["start"])).total_seconds())
        except ValueError:
            dur = "?"
        end = s["end"] if s["stopped"] else f'{s["end"]} (last line logged)'
        srows.append(f'<tr><td>{E(s["start"])}</td><td>{E(end)}</td><td>{E(dur)}</td>'
                     f'<td>{E(str(s["interval"]) + " s") if s["interval"] else "?"}</td><td>{len(evs)}</td></tr>')
        if evs and len(tls) < 6:
            tls.append(f'<h3 style="margin:14px 0 4px;font-size:13px">Run starting {E(s["start"])} '
                       f'<span class="muted">({len(evs)} events, {E(dur)})</span></h3><div class="tl">{_timeline(switches, s, evs)}</div>')
    # events newest first, grouped into bursts (events less than 60 s apart)
    erows, prev, shown = [], None, events[-400:]
    bursts = []
    for e in shown:
        if prev is None or (_dt(e[0]) - _dt(prev[0])).total_seconds() > 60:
            bursts.append([])
        bursts[-1].append(e)
        prev = e
    for b in reversed(bursts):
        sws = sorted({e[1] for e in b})
        if len(b) > 1:
            erows.append(f'<tr class="burst"><td colspan="3">{E(b[0][0])} - {len(b)} events on {len(sws)} switch'
                         f'{"es" if len(sws) != 1 else ""} within {fmt_dur((_dt(b[-1][0]) - _dt(b[0][0])).total_seconds())}</td></tr>')
        for ts, sw, what in reversed(b):
            erows.append(f'<tr><td>{E(ts)}</td><td>{E(sw)}</td><td class="k-{event_kind(what)}">{E(what)}</td></tr>')
    more = f'<p class="muted">Showing the newest {len(shown)} of {len(events)} events.</p>' if len(events) > len(shown) else ""
    summary = (f"{len(sessions)} monitor run{'s' if len(sessions) != 1 else ''}, about {fmt_dur(watched)} watched in total, "
               f"{len(events)} event{'s' if len(events) != 1 else ''} recorded.")
    legend = ('<div class="legend"><span><i class="dot" style="background:var(--bad)"></i>root changed / switch not answering</span>'
              '<span><i class="dot" style="background:var(--warn)"></i>topology change / root port changed</span>'
              '<span><i class="dot" style="background:var(--root)"></i>switch answering again</span>'
              '<span>Hover a dot for the detail.</span></div>')
    return f"""<section class="card"><h2>Live monitor</h2><p>{E(summary)}</p>
<p class="muted">From the monitor-mode logs (Diagnostics &gt; 6). Monitor mode checks each switch every few seconds,
so a flip that happens and reverts between checks shows up as a topology change or root-history count,
not as the root change itself. Events on several switches within seconds of each other are usually one network event.</p>
{('<h3 style="margin:10px 0 4px;font-size:13px">By switch</h3><div class="tbl"><table><tr><th>Switch</th><th>Root changes</th>'
  '<th>Root port changes</th><th>Topology changes</th><th>Not answering</th><th>Last event</th></tr>' + crow + '</table></div>') if crow else
 '<p class="k-up">No spanning-tree changes were seen while monitoring.</p>'}
{''.join(tls) and (legend + ''.join(tls))}
<h3 style="margin:14px 0 4px;font-size:13px">Monitor runs</h3><div class="tbl"><table><tr><th>Started</th><th>Ended</th><th>Length</th>
<th>Check interval</th><th>Events</th></tr>{''.join(srows)}</table></div>
{('<h3 style="margin:14px 0 4px;font-size:13px">Events, newest first</h3><div class="tbl"><table><tr><th>Time</th><th>Switch</th><th>What</th></tr>'
  + ''.join(erows) + '</table></div>' + more) if erows else ''}
</section>"""
