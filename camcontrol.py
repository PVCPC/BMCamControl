"""Blackmagic camera remote control - local server.

Serves index.html and forwards /cam/* to the camera's REST API, which
avoids browser CORS limits. Standard library only.

    python camcontrol.py [camera-ip] [--no-browser]

The camera is found, in order, from: the IP given on the command line, the
last camera this app connected to (saved in last_camera.txt), the camera's
default network name, and cameras cabled directly to this computer (arp).
"""
import ftplib
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8765
HERE = Path(__file__).resolve().parent
DEFAULT_CANDIDATES = ["Cinema-Camera-6K.local"]  # default network name; other models differ
LAST_FILE = HERE / "last_camera.txt"  # remembers the last camera that answered

DISPLAYS = ["LCD", "HDMI", "Viewfinder", "Stream"]  # order of the LUT slots inside a preset
LUT_DIR = "LUTs"  # folder on the card that uploaded LUTs go into
LUT_ROOT = "/settings/user/luts/"  # where the camera keeps imported LUTs
WORK_PRESET = "CamControl LUT.cset"  # scratch preset used to switch LUTs

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
state = {"ip": ARGS[0] if ARGS else None, "product": None}
lock = threading.Lock()


def load_last():
    try:
        return LAST_FILE.read_text().strip() or None
    except OSError:
        return None


def connected(host, info):
    with lock:
        state["ip"], state["product"] = host, info
    try:
        LAST_FILE.write_text(host + "\n")
    except OSError:
        pass  # read-only folder: just don't remember it


def probe(host, timeout=1.5):
    """Return product info if host answers the Blackmagic REST API."""
    try:
        url = f"http://{host}/control/api/v1/system/product"
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read() or b"{}")
            return data if "productName" in data else None
    except Exception:
        return None


def arp_candidates():
    """Link-local and USB-network neighbours, where a directly cabled camera lives."""
    windows = sys.platform == "win32"
    try:
        # -n: macOS/Linux arp otherwise does slow reverse-DNS lookups and times out
        out = subprocess.run(["arp", "-a"] if windows else ["arp", "-an"],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    if windows:  # only learned (dynamic) entries; skips static broadcast/multicast ones
        ips = re.findall(r"\b(169\.254\.\d+\.\d+|172\.25\.\d+\.\d+)\s+[0-9a-f-]{17}\s+dynamic", out, re.I)
    else:  # "? (169.254.1.2) at 7c:2e:... on en5"; skip unanswered entries
        ips = re.findall(r"\((169\.254\.\d+\.\d+|172\.25\.\d+\.\d+)\) at (?!\(incomplete\))", out)
    return list(dict.fromkeys(ips))


def discover():
    candidates = [h for h in (state["ip"], load_last()) if h] + DEFAULT_CANDIDATES + arp_candidates()
    candidates = list(dict.fromkeys(candidates))
    # probe in parallel: on macOS a missing .local name alone takes ~5s to fail
    with ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(probe, candidates))
    for host, info in zip(candidates, results):  # keep priority order
        if info:
            connected(host, info)
            return True
    with lock:
        state["product"] = None
    return False


# ---- LUTs ----
# The REST API can only toggle display LUTs. Which LUT each display uses lives in
# preset files (protobuf), so to switch LUTs we snapshot the camera into a preset,
# rewrite the LUT paths, upload it and activate it. The camera only applies LUTs
# it has imported, so new ones go onto the card for a one-time import in the menu.
lut_lock = threading.Lock()


def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7f) << s
        s += 7
        if c < 0x80:
            return r, i


def _enc_varint(n):
    out = bytearray()
    while True:
        c, n = n & 0x7f, n >> 7
        out.append(c | 0x80 if n else c)
        if not n:
            return bytes(out)


def pb_fields(b):
    i, out = 0, []
    while i < len(b):
        k, i = _varint(b, i)
        f, t = k >> 3, k & 7
        if t == 0:
            v, i = _varint(b, i)
        elif t == 1:
            v, i = b[i:i + 8], i + 8
        elif t == 5:
            v, i = b[i:i + 4], i + 4
        elif t == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        else:
            raise ValueError(f"unsupported wire type {t}")
        out.append((f, t, v))
    return out


def pb_build(fields):
    out = bytearray()
    for f, t, v in fields:
        out += _enc_varint(f << 3 | t)
        if t == 0:
            out += _enc_varint(v)
        elif t == 2:
            out += _enc_varint(len(v)) + v
        else:
            out += v
    return bytes(out)


def preset_luts(cset, new=None):
    """Per-display LUT paths in a preset; with new (list, None = keep), the rewritten preset.

    The camera leaves the LUT entries out of a preset when no display has a LUT, so when
    rewriting, all four entries are written back in display order rather than edited in place.
    """
    found, top = [], []
    for f, t, v in pb_fields(cset):
        if f == 10:
            sec = pb_fields(v)
            if len(sec) > 1 and sec[0][2] == b"metering":
                inner = pb_fields(sec[1][2])
                found = [x[2].decode() for x in inner if x[0] == 101]
                if new is not None:
                    paths = [new[i] if new[i] is not None else (found[i] if i < len(found) else "")
                             for i in range(len(DISPLAYS))]
                    at = next((k for k, x in enumerate(inner) if x[0] == 101), len(inner))
                    inner = [x for x in inner if x[0] != 101]
                    inner[at:at] = [(101, 2, p.encode()) for p in paths]
                    sec[1] = (sec[1][0], 2, pb_build(inner))
                    v = pb_build(sec)
        top.append((f, t, v))
    return found if new is None else pb_build(top)


def cam(path, method="GET", body=None, ctype="application/json", headers=None):
    req = urllib.request.Request(f"http://{state['ip']}/control/api/v1{path}", data=body, method=method)
    if body is not None:
        req.add_header("Content-Type", ctype)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read()


def active_disk():
    ws = json.loads(cam("/media/workingset")).get("workingset") or []
    disk = next((d for d in ws if d and d.get("activeDisk")), None) or next((d for d in ws if d), None)
    return disk["deviceName"] if disk else None


def card_luts(disk):
    names = set()
    with ftplib.FTP(state["ip"], timeout=10) as ftp:
        ftp.login()
        for folder in (f"/{disk}/{LUT_DIR}", f"/{disk}"):
            try:
                names |= {n.rsplit("/", 1)[-1] for n in ftp.nlst(folder)}
            except ftplib.error_perm:
                pass
    return sorted((n for n in names if n.lower().endswith(".cube") and not n.startswith("._")), key=str.lower)


def lut_state():
    q = urllib.parse.quote(WORK_PRESET)
    with lut_lock:
        cam(f"/presets/{q}", "PUT")  # snapshot the current camera state
        paths = preset_luts(cam(f"/presets/{q}"))
    enabled = {}
    for d in DISPLAYS:
        try:
            enabled[d] = json.loads(cam(f"/monitoring/{d}/displayLUT")).get("enabled")
        except Exception:
            enabled[d] = None
    disk = active_disk()
    return {"displays": DISPLAYS, "enabled": enabled, "disk": disk,
            "luts": {d: (paths[i].rsplit("/", 1)[-1] if i < len(paths) else "") for i, d in enumerate(DISPLAYS)},
            "card": card_luts(disk) if disk else []}


def lut_apply(luts, enabled):
    """luts: {display: LUT file name, "" for none}; enabled: {display: bool}."""
    q = urllib.parse.quote(WORK_PRESET)
    with lut_lock:
        if luts:
            cam(f"/presets/{q}", "PUT")
            # None = keep the display's current LUT; "" = no LUT (an empty path, not the bare LUT folder)
            new = [(LUT_ROOT + luts[d] if luts[d] else "") if d in luts else None for d in DISPLAYS]
            cset = preset_luts(cam(f"/presets/{q}"), new)
            cam(f"/presets/{q}", "DELETE")  # uploading over an existing name would add a "1" suffix
            added = json.loads(cam("/presets", "POST", cset, "application/octet-stream",
                                   {"Content-Disposition": f'attachment; filename="{WORK_PRESET}"'}))
            cam("/presets/active", "PUT", json.dumps({"preset": added["presetAdded"] + ".cset"}).encode())
        for d, on in enabled.items():
            cam(f"/monitoring/{d}/displayLUT", "PUT", json.dumps({"enabled": bool(on)}).encode())


def lut_upload(name, data):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if not name.lower().endswith(".cube"):
        raise ValueError("only .cube files are supported")
    if b"LUT_3D_SIZE" not in data[:8192] and b"LUT_1D_SIZE" not in data[:8192]:
        raise ValueError(f"{name} doesn't look like a .cube LUT")
    disk = active_disk()
    if not disk:
        raise ValueError("no card in the camera")
    with ftplib.FTP(state["ip"], timeout=30) as ftp:
        ftp.login()
        try:
            ftp.mkd(f"/{disk}/{LUT_DIR}")
        except (ftplib.error_perm, ftplib.error_temp):
            pass  # already exists (the camera answers 451 rather than 550)
        ftp.storbinary(f"STOR /{disk}/{LUT_DIR}/{name}", io.BytesIO(data))
    return name


# ---- card browser / downloads (over the camera's FTP server) ----
MEDIA_FOLDERS = {"clips": "", "stills": "Stills", "proxies": "Proxy"}
MEDIA_EXT = {"clips": (".braw",), "stills": (".braw", ".dng", ".jpg"), "proxies": (".mp4", ".mov")}


def media_list(folder):
    """Files in one folder of the active card, newest first: name, path, size, modified."""
    disk = active_disk()
    if not disk:
        raise ValueError("no card in the camera")
    base = f"/{disk}/{MEDIA_FOLDERS[folder]}".rstrip("/")
    out = []
    with ftplib.FTP(state["ip"], timeout=20) as ftp:
        ftp.login()
        try:
            names = [n.rsplit("/", 1)[-1] for n in ftp.nlst(base)]
        except ftplib.error_perm:
            names = []  # folder doesn't exist on this card
        for n in names:
            if n.startswith(".") or not n.lower().endswith(MEDIA_EXT[folder]):
                continue  # skip macOS ._ files and anything that isn't media
            path = f"{base}/{n}"
            try:
                size = ftp.size(path)
                mod = ftp.sendcmd(f"MDTM {path}").split()[-1]  # YYYYMMDDHHMMSS (camera clock)
            except ftplib.all_errors:
                size, mod = None, ""
            out.append({"name": n, "path": path, "size": size, "modified": mod})
    out.sort(key=lambda e: (e["modified"], e["name"]), reverse=True)
    return {"disk": disk, "folder": folder, "files": out}


# BRAW still previews, decoded on this computer with Blackmagic's free RAW SDK (macOS: tools/brawframe).
BRAWFRAME = HERE / "tools" / "brawframe" / "brawframe"
PREVIEW_DIR = Path(tempfile.gettempdir()) / "bmcamcontrol-previews"
PREVIEW_SIZES = {"thumb": ("eighth", 320), "view": ("quarter", 1800), "full": ("full", 0)}
PREVIEW_MAX_BYTES = 300_000_000  # stills only; clips are previewed with their proxies
preview_sem = threading.Semaphore(2)


def media_preview(path, size):
    if sys.platform != "darwin" or not BRAWFRAME.exists():
        raise ValueError("still previews need the free Blackmagic RAW SDK: install it, then run tools/brawframe/build.sh")
    scale, px = PREVIEW_SIZES[size]
    with preview_sem:
        with ftplib.FTP(state["ip"], timeout=30) as ftp:
            ftp.login()
            nbytes = ftp.size(path)
            if nbytes > PREVIEW_MAX_BYTES:
                raise ValueError("too big to preview here; play its proxy or download it")
            key = hashlib.sha1(f"{path}|{nbytes}".encode()).hexdigest()[:16]
            out = PREVIEW_DIR / f"{key}-{size}.jpg"
            if out.exists():
                return out.read_bytes()
            PREVIEW_DIR.mkdir(exist_ok=True)
            src = PREVIEW_DIR / f"{key}.braw"
            if not src.exists():
                part = PREVIEW_DIR / f"{key}.part"
                with open(part, "wb") as fh:
                    ftp.retrbinary(f"RETR {path}", fh.write)
                part.replace(src)
        bmp = PREVIEW_DIR / f"{key}-{size}.bmp"
        r = subprocess.run([str(BRAWFRAME), str(src), str(bmp), scale], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise ValueError("could not decode: " + (r.stderr.strip() or r.stdout.strip() or str(r.returncode)))
        cmd = ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "88"] + (["-Z", str(px)] if px else [])
        subprocess.run(cmd + [str(bmp), "--out", str(out)], capture_output=True, timeout=60, check=True)
        bmp.unlink(missing_ok=True)
        return out.read_bytes()


def media_path_ok(path):
    disk = active_disk()
    return bool(disk) and path.startswith(f"/{disk}/") and ".." not in path and "\\" not in path


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # keep the console quiet; polling would flood it

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else None

    def route(self):
        path = self.path
        if path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/_status":
            self.send_json({"ip": state["ip"], "product": state["product"]})
        elif path == "/_discover":
            ok = discover()
            self.send_json({"ok": ok, "ip": state["ip"], "product": state["product"]})
        elif path == "/_setip":
            ip = json.loads(self.read_body() or b"{}").get("ip", "").strip()
            info = probe(ip, timeout=3) if ip else None
            if info:
                connected(ip, info)
            self.send_json({"ok": bool(info), "ip": state["ip"], "product": state["product"]})
        elif path.startswith("/_lut/"):
            self.lut(path)
        elif path.startswith("/_media/"):
            self.media(path)
        elif path.startswith("/cam/"):
            self.forward(path[len("/cam"):])
        else:
            self.send_json({"error": "not found"}, 404)

    def lut(self, path):
        if not state["ip"]:
            return self.send_json({"error": "no camera"}, 503)
        try:
            if path == "/_lut/state":
                return self.send_json(lut_state())
            if path == "/_lut/apply":
                req = json.loads(self.read_body() or b"{}")
                lut_apply(req.get("luts") or {}, req.get("enabled") or {})
                return self.send_json({"ok": True})
            if path == "/_lut/upload":
                name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
                return self.send_json({"ok": True, "name": lut_upload(name, self.read_body() or b"")})
        except urllib.error.HTTPError as e:
            return self.send_json({"error": f"camera said {e.code}: {e.read()[:200].decode(errors='replace')}"}, 502)
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        self.send_json({"error": "not found"}, 404)

    def media(self, path):
        if not state["ip"]:
            return self.send_json({"error": "no camera"}, 503)
        url = urllib.parse.urlsplit(path)
        q = dict(urllib.parse.parse_qsl(url.query))
        try:
            if url.path == "/_media/list" and q.get("folder") in MEDIA_FOLDERS:
                return self.send_json(media_list(q["folder"]))
            if url.path == "/_media/preview" and q.get("size") in PREVIEW_SIZES:
                if not media_path_ok(q.get("path", "")):
                    return self.send_json({"error": "bad path"}, 400)
                body = media_preview(q["path"], q["size"])
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "max-age=86400")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            if url.path == "/_media/file":
                return self.media_file(q.get("path", ""), q.get("inline") == "1")
        except urllib.error.HTTPError as e:
            return self.send_json({"error": f"camera said {e.code}"}, 502)
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        self.send_json({"error": "not found"}, 404)

    def media_file(self, path, inline):
        """Stream a file from the card. Supports Range so proxies can play and seek in the page."""
        if not media_path_ok(path):
            return self.send_json({"error": "bad path"}, 400)
        if json.loads(cam("/transports/0/record")).get("recording"):
            return self.send_json({"error": "the camera is recording; download when it stops"}, 409)
        name = path.rsplit("/", 1)[-1]
        with ftplib.FTP(state["ip"], timeout=30) as ftp:
            ftp.login()
            size = ftp.size(path)
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:  # suffix range: last N bytes
                    start = max(0, size - int(m.group(2)))
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            ctype = "video/mp4" if name.lower().endswith(".mp4") else "video/quicktime" if name.lower().endswith(".mov") \
                else "application/octet-stream"
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            disp = "inline" if inline else "attachment"
            self.send_header("Content-Disposition", f"{disp}; filename*=UTF-8''{urllib.parse.quote(name)}")
            self.end_headers()
            left = end - start + 1

            class Done(Exception):
                pass

            def write(chunk):
                nonlocal left
                chunk = chunk[:left]
                self.wfile.write(chunk)  # raises if the browser cancels; that ends the transfer
                left -= len(chunk)
                if left <= 0:
                    raise Done

            ftp.voidcmd("TYPE I")
            conn = ftp.transfercmd(f"RETR {path}", rest=start or None)
            try:
                while left > 0:
                    data = conn.recv(1 << 20)
                    if not data:
                        break
                    write(data)
            except (Done, BrokenPipeError, ConnectionResetError):
                pass
            finally:
                conn.close()
                try:
                    ftp.abort() if left > 0 else ftp.voidresp()
                except ftplib.all_errors:
                    pass

    def forward(self, cam_path):
        if not state["ip"]:
            return self.send_json({"error": "no camera"}, 503)
        body = self.read_body()
        req = urllib.request.Request(f"http://{state['ip']}{cam_path}", data=body, method=self.command)
        if body:
            req.add_header("Content-Type", self.headers.get("Content-Type", "application/json"))
        try:
            with urllib.request.urlopen(req, timeout=15) as r:  # sensor-mode changes can be slow
                code, ctype, data = r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            code, ctype, data = e.code, e.headers.get("Content-Type", ""), e.read()
        except Exception as e:
            return self.send_json({"error": f"camera unreachable: {e}"}, 502)
        self.send_response(code)
        if ctype:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_PUT = do_POST = do_DELETE = route


if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}/"
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Camera control running at {url}  (Ctrl+C to quit)", flush=True)

    def initial_discover():
        print("Looking for camera...", flush=True)
        print(f"  found {state['product']['productName']} at {state['ip']}" if discover()
              else "  not found yet - use 'Find camera' in the app once it's connected", flush=True)

    threading.Thread(target=initial_discover, daemon=True).start()
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
