"""VPN check / fix for THIS computer (not the switches).

Araknis routers' OpenVPN server can black-hole full-size packets. Over the
tunnel, large outputs (switch backups, web pages, FTP) stall. The cure is a
smaller tunnel MTU in the VPN profile:

    tun-mtu 1200
    mssfix 1160

This module finds OpenVPN profiles (.ovpn) on this computer, shows which ones
point at an Araknis router, and adds those two lines (after backing the file
up). The change applies the next time the VPN connects. It also shows the
current tunnel MTU.
"""
import datetime as dt
import glob
import os
import re
import shutil
import subprocess
import sys

MTU, MSS = 1200, 1160
MARK = f"# Araknis VPN fix: smaller packets so large transfers don't stall\ntun-mtu {MTU}\nmssfix {MSS}\n"


def profile_dirs():
    h = os.path.expanduser("~")
    if sys.platform == "darwin":
        return [os.path.join(h, "Library", "Application Support", "OpenVPN Connect", "profiles"),
                os.path.join(h, "Library", "Application Support", "Tunnelblick", "Configurations"),
                os.path.join(h, "Downloads")]
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", os.path.join(h, "AppData", "Roaming"))
        return [os.path.join(appdata, "OpenVPN Connect", "profiles"),
                os.path.join(h, "OpenVPN", "config"),
                os.path.join(h, "Downloads")]
    return [os.path.join(h, ".config", "openvpn"), "/etc/openvpn/client", os.path.join(h, "Downloads")]


def find_profiles(extra_dir=None):
    out = []
    dirs = profile_dirs() + ([extra_dir] if extra_dir else [])
    seen = set()
    for d in dirs:
        deep = os.path.basename(d) != "Downloads"     # don't crawl the whole Downloads folder
        pat = os.path.join(d, "**", "*.ovpn") if deep else os.path.join(d, "*.ovpn")
        for p in sorted(glob.glob(pat, recursive=deep)):
            if p in seen:
                continue
            seen.add(p)
            if "backup" in p.lower():
                continue
            try:
                txt = open(p, errors="replace").read()
            except OSError:
                continue
            m = re.search(r"^\s*remote\s+(\S+)(?:\s+(\d+))?", txt, re.M)
            name = None
            if p.startswith(os.path.join(os.path.expanduser("~"), "Library", "Application Support", "OpenVPN Connect")) \
                    or "OpenVPN Connect" in p:
                name = "OpenVPN Connect (stored copy)"
            elif "Tunnelblick" in p:
                name = "Tunnelblick"
            else:
                name = os.path.basename(os.path.dirname(p))
            mt = re.search(r"^\s*tun-mtu\s+(\d+)", txt, re.M)
            out.append({"path": p, "remote": m.group(1) if m else "?", "port": (m.group(2) if m else "") or "",
                        "where": name, "araknis": bool(m and re.search(r"araknis", m.group(1), re.I)),
                        "mtu": int(mt.group(1)) if mt else None,
                        "writable": os.access(p, os.W_OK)})
    return out


def patch_text(txt):
    """Return text with tun-mtu/mssfix set. Directives go before the first
    inline block (<ca>, <cert>...), never inside one."""
    lines = txt.split("\n")
    lines = [l for l in lines if not re.match(r"^\s*(tun-mtu|mssfix|link-mtu|fragment)\b", l)
             and not l.startswith("# Araknis VPN fix")]
    out, done = [], False
    for l in lines:
        if not done and re.match(r"^\s*<\w", l):
            out.append(MARK.rstrip("\n"))
            done = True
        out.append(l)
    if not done:
        out.append(MARK.rstrip("\n"))
    return "\n".join(out)


def patch_file(path, backup_root):
    os.makedirs(backup_root, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    bk = os.path.join(backup_root, f"{stamp}_{os.path.basename(path)}")
    shutil.copy2(path, bk)
    txt = open(path, errors="replace").read()
    nl = "\r\n" if "\r\n" in txt else "\n"
    new = patch_text(txt.replace("\r\n", "\n")).replace("\n", nl)
    with open(path, "w", newline="") as f:
        f.write(new)
    return bk


def tunnel_mtus():
    """List VPN tunnel interfaces and their MTU, as text lines."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=10).stdout
            res = []
            for blk in re.split(r"\n(?=\S)", out):
                m = re.match(r"^(utun\d+|tun\d+|tap\d+):.*mtu (\d+)", blk)
                ip = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", blk)
                if m and ip:
                    res.append((m.group(1), int(m.group(2)), ip.group(1)))
            return res
        if os.name == "nt":
            out = subprocess.run(["netsh", "interface", "ipv4", "show", "subinterfaces"],
                                 capture_output=True, text=True, timeout=10).stdout
            res = []
            for l in out.splitlines():
                m = re.match(r"^\s*(\d+)\s+\d+\s+\d+\s+\d+\s+(.+?)\s*$", l)
                if m and re.search(r"openvpn|tap|wintun|tun|vpn", m.group(2), re.I):
                    res.append((m.group(2), int(m.group(1)), ""))
            return res
        out = subprocess.run(["ip", "-o", "link"], capture_output=True, text=True, timeout=10).stdout
        return [(m.group(1), int(m.group(2)), "") for m in re.finditer(r"\d+: (tun\d+|tap\d+)[^\n]*mtu (\d+)", out)]
    except Exception:
        return []


def temp_fix_command(iface):
    if sys.platform == "darwin":
        return f"sudo ifconfig {iface} mtu {MTU}"
    if os.name == "nt":
        return f'netsh interface ipv4 set subinterface "{iface}" mtu={MTU} store=active   (in an Administrator Command Prompt)'
    return f"sudo ip link set dev {iface} mtu {MTU}"
