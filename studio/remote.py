"""Use the studio from a phone. OFF by default: then only this PC (127.0.0.1) can open it, exactly as before.

"Use from my phone (same Wi-Fi)": the studio ALSO listens on this PC's home-network address (192.168.x.x, 10.x.x.x,
172.16-31.x.x) and only answers devices with such an address. "Use from anywhere with Tailscale": the same for this
PC's Tailscale address (100.64.0.0/10) and its *.ts.net name. Tailscale itself is installed by the owner (not here).
Always: the normal password, CSRF token on every change, host names must be an IP address (or localhost / *.ts.net),
so a web page on the internet cannot reach the studio through DNS tricks; wrong passwords are slowed per device."""
import ipaddress
import threading
import time

import psutil

import store

DEFAULTS = {"remote_lan": False, "remote_tailscale": False}
TS_NET = ipaddress.ip_network("100.64.0.0/10")
_servers = {}          # ip -> (server, thread)
_lock = threading.Lock()
PORT = None


def settings():
    return {k: bool(store.get_setting(k, v)) for k, v in DEFAULTS.items()}


def kind_of(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if a.is_loopback:
        return "local"
    if a.version == 4 and a in TS_NET:
        return "tailscale"
    if a.version == 4 and a.is_private and not a.is_link_local:
        return "lan"
    return None


def my_addresses():
    """This PC's IPv4 addresses that a phone could use: {"lan": [...], "tailscale": [...]}."""
    out = {"lan": [], "tailscale": []}
    for name, addrs in psutil.net_if_addrs().items():
        for a in addrs:
            if getattr(a, "family", None) is not None and str(a.family).endswith("AF_INET"):
                k = kind_of(a.address)
                if k in out and a.address not in out[k]:
                    out[k].append(a.address)
    return out


def allowed_client(ip):
    k, s = kind_of(ip), settings()
    return k == "local" or (k == "lan" and s["remote_lan"]) or (k == "tailscale" and s["remote_tailscale"])


def allowed_host(host, port):
    """Host header check (DNS rebinding): IP literal of this PC, localhost, or a Tailscale *.ts.net name."""
    h, _, p = (host or "").rpartition(":")
    if p != str(port):
        return False
    if h in ("127.0.0.1", "localhost"):
        return True
    s = settings()
    if s["remote_tailscale"] and h.endswith(".ts.net"):
        return True
    k = kind_of(h)
    mine = my_addresses()
    return (k == "lan" and s["remote_lan"] and h in mine["lan"]) or (k == "tailscale" and s["remote_tailscale"] and h in mine["tailscale"])


def apply(app, port):
    """Start / stop the extra listeners so they match the switches. Returns the phone addresses in use."""
    global PORT
    PORT = port
    from werkzeug.serving import make_server
    s, mine = settings(), my_addresses()
    want = set((mine["lan"] if s["remote_lan"] else []) + (mine["tailscale"] if s["remote_tailscale"] else []))
    problems = []
    with _lock:
        for ip in list(_servers):
            if ip not in want:
                srv, _ = _servers.pop(ip)
                srv.shutdown()
        for ip in want:
            if ip in _servers:
                continue
            try:
                srv = make_server(ip, port, app, threaded=True)
            except OSError as e:
                problems.append(f"{ip}: {e}")
                continue
            t = threading.Thread(target=srv.serve_forever, daemon=True, name=f"web-{ip}")
            t.start()
            _servers[ip] = (srv, t)
    return {"listening": sorted(_servers), "problems": problems}


def status(port):
    s, mine = settings(), my_addresses()
    urls = [f"http://{ip}:{port}/" for ip in sorted(_servers)]
    return {**s, "addresses": mine, "listening": sorted(_servers), "urls": urls}


# wrong passwords: slowed per device (5 tries, then a pause that grows)
_fails = {}


def login_blocked(ip):
    f = _fails.get(ip)
    return max(0, int(f["until"] - time.time())) if f and time.time() < f["until"] else 0


def login_failed(ip):
    f = _fails.setdefault(ip, {"count": 0, "until": 0, "level": 0})
    f["count"] += 1
    if f["count"] >= 5:
        f["level"] += 1
        f.update(count=0, until=time.time() + min(900, 60 * 2 ** (f["level"] - 1)))


def login_ok(ip):
    _fails.pop(ip, None)
