"""Wi-Fi client lists from Araknis access points (read-only, over the AP's own HTTPS web API).

The same list the AP's "Wi-Fi Status" page shows: every connected device with its band,
SSID, name, IP, signal and traffic. Nothing is ever changed on the AP.

  AN-830 style (React web UI):  POST /api/gui/sys/login  -> token (expires after ~10-15 min)
                                GET  /api/gui/wireless/stations
  LuCI style (AN-520-AP-O, AN-820-AP-I fw 2.x):  POST /cgi-bin/luci/html (username, password) -> session URL (stok)
                                POST <session>/ajax_client  (empty body)

The login is kept and reused; it is renewed only when the AP says it has expired, so the
AP's own log doesn't fill with a login line every minute.
"""
import http.cookiejar
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE          # APs use self-signed certificates

BANDS_520 = {"wifi0": "2.4GHZ", "wifi1": "5GHZ", "wifi2": "6GHZ"}


def _int(x):
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


def parse_830(j):
    if not isinstance(j, dict) or not isinstance(j.get("client_list"), list):
        return None
    out = []
    for c in j["client_list"]:
        if not isinstance(c, dict) or not c.get("cmac"):
            continue
        out.append({"mac": str(c["cmac"]).lower(), "band": c.get("interface") or "", "ssid": c.get("ssid") or "",
                    "name": c.get("name") or "", "ip": c.get("cip") or "", "signal": _int(c.get("signal")),
                    "rx": _int(c.get("rx")), "tx": _int(c.get("tx")), "connected_for": ""})
    return out


def parse_520(j):
    if not isinstance(j, dict) or not any(k in j for k in BANDS_520):
        return None
    out = []
    for w, band in BANDS_520.items():
        for vap in (j.get(w) or {}).values():
            if not isinstance(vap, dict):
                continue
            for i in range(1, (_int(vap.get("length")) or 0) + 1):
                c = vap.get(str(i))
                if not isinstance(c, dict) or not c.get("ADDR"):
                    continue
                out.append({"mac": str(c["ADDR"]).lower(), "band": band, "ssid": vap.get("ssid") or "",
                            "name": c.get("DEV_NAME") or "", "ip": "", "signal": _int(c.get("RSSI")),
                            "rx": _int(c.get("RXBYTES")), "tx": _int(c.get("TXBYTES")),
                            "connected_for": c.get("ASSOCTIME") or ""})
    return out


def kind_for(model):
    """'520' for the LuCI-based APs (AN-520, AN-820), '830' (the newer web API) for everything else.
    An AP that turns out to be the other kind is switched over at login (see APWeb.login)."""
    return "520" if model and ("520" in model or "820" in model) else "830"


class APWeb:
    def __init__(self, ip, user, password, kind="830", timeout=20):
        self.ip, self.user, self.pw, self.kind, self.timeout = ip, user, password, kind, timeout
        self.token = None
        self.base = None
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_CTX),
                                                  urllib.request.HTTPCookieProcessor(self.jar))

    def _req(self, url, data=None, headers=None, method=None):
        r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        with self.opener.open(r, timeout=self.timeout) as resp:
            return resp.geturl(), resp.read()

    def login(self):
        if self.kind == "520":
            self.jar.clear()
            body = urllib.parse.urlencode({"username": self.user, "password": self.pw}).encode()
            url, _ = self._req(f"https://{self.ip}/cgi-bin/luci/html", body)
            if "stok=" not in url:
                raise RuntimeError("the AP refused the web login")
            self.base = url.split("/html/")[0] + "/html/"
        else:
            body = json.dumps({"login": {"username": self.user, "password": self.pw}}).encode()
            try:
                _, raw = self._req(f"https://{self.ip}/api/gui/sys/login", body, {"Content-Type": "application/json"})
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                self.kind = "520"         # no newer web API on this AP: it uses the LuCI pages
                return self.login()
            tok = ((json.loads(raw or b"{}") or {}).get("login") or {}).get("token")
            if not tok:
                raise RuntimeError("the AP refused the web login")
            self.token = tok

    def _fetch(self):
        if self.kind == "520":
            _, raw = self._req(self.base + "ajax_client", b"")
            return parse_520(json.loads(raw))
        _, raw = self._req(f"https://{self.ip}/api/gui/wireless/stations",
                           headers={"Authorization": f"Bearer {self.token}"})
        return parse_830(json.loads(raw))

    def clients(self):
        """List of client dicts. Logs in only when there's no session or it has expired."""
        if (self.kind == "520" and self.base) or (self.kind != "520" and self.token):
            try:
                got = self._fetch()
                if got is not None:
                    return got
            except (ValueError, OSError):
                pass                      # expired session: answers with HTML / an error -> log in again
        self.login()
        got = self._fetch()
        if got is None:
            raise RuntimeError("the AP didn't return a client list")
        return got


def summarise(clients, weak=-75):
    by_band, by_ssid = {}, {}
    for c in clients:
        by_band[c["band"]] = by_band.get(c["band"], 0) + 1
        by_ssid[c["ssid"]] = by_ssid.get(c["ssid"], 0) + 1
    w = sorted((c for c in clients if c.get("signal") is not None and c["signal"] <= weak), key=lambda c: c["signal"])
    return {"count": len(clients), "by_band": by_band, "by_ssid": by_ssid, "weak": len(w),
            "weakest": [{"mac": c["mac"], "name": c["name"], "signal": c["signal"]} for c in w[:5]]}


def label(c):
    n = c.get("name") or "?"
    return f"{c['mac']} {n}" + (f" ({c['ip']})" if c.get("ip") else "")


def diff(prev, cur, answered):
    """prev/cur: {mac: client dict incl. 'ap'}. answered: APs read this round.
    Returns (events, new_state). Devices on an AP that didn't answer are kept, not reported as gone."""
    events, state = [], {}
    for m, c in cur.items():
        p = prev.get(m)
        if p:
            c.setdefault("name", p.get("name"))
            if not c.get("name"):
                c["name"] = p.get("name") or ""
            if not c.get("ip"):
                c["ip"] = p.get("ip") or ""
        if not p:
            events.append(("JOIN", c["ap"], f"{label(c)} on {c['ap']} {c['band']} \"{c['ssid']}\" signal {c.get('signal')}"))
        elif p["ap"] != c["ap"]:
            events.append(("ROAM", c["ap"], f"{label(c)} {p['ap']} {p['band']} {p.get('signal')} -> "
                                            f"{c['ap']} {c['band']} {c.get('signal')}"))
        elif p["band"] != c["band"]:
            events.append(("BAND", c["ap"], f"{label(c)} on {c['ap']} {p['band']} -> {c['band']} signal {c.get('signal')}"))
        if p and p.get("ip") and c.get("ip") and p["ip"] != c["ip"]:
            events.append(("IP", c["ap"], f"{label(c)} {p['ip']} -> {c['ip']}"))
        state[m] = c
    for m, p in prev.items():
        if m in cur:
            continue
        if p["ap"] in answered:
            events.append(("LEAVE", p["ap"], f"{label(p)} from {p['ap']} {p['band']}, last signal {p.get('signal')}"))
        else:
            state[m] = p
    return events, state


def merge(per_ap):
    """{ap: [clients]} -> {mac: client with 'ap'}; a device listed by two APs keeps the stronger signal."""
    cur = {}
    for ap, lst in per_ap.items():
        for c in lst:
            c = dict(c, ap=ap)
            o = cur.get(c["mac"])
            if o is None or (c.get("signal") or -999) > (o.get("signal") or -999):
                cur[c["mac"]] = c
    return cur
