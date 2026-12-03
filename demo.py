"""Try the app without a camera.

Runs the normal app against a simulated camera, so you can see the
interface. Nothing is sent to a real camera. Settings change when you click,
but the values are made up.

    python demo.py [--no-browser]
"""
import json
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import camcontrol

START = time.time()
FORMATS = [
    {"recordResolution": {"width": w, "height": h}, "sensorResolution": {"width": sw, "height": sh},
     "resolutionDescriptor": {"description": desc, "aspectRatio": ar},
     "codecs": ["BRaw:Q0", "BRaw:Q1", "BRaw:Q3", "BRaw:Q5", "BRaw:3_1", "BRaw:5_1", "BRaw:8_1", "BRaw:12_1"],
     "frameRates": ["23.98", "24", "25", "29.97", "30", "50", "59.94", "60"],
     "minOffSpeedFrameRate": 1, "maxOffSpeedFrameRate": mx}
    for w, h, sw, sh, desc, ar, mx in [
        (6048, 4032, 6048, 4032, "6K Open Gate", "3:2", 36),
        (6048, 3200, 6048, 3200, "6K 17:9", "17:9", 48),
        (4096, 2160, 6048, 3200, "4K DCI", "17:9", 60),
        (3840, 2160, 6048, 3400, "UHD", "16:9", 60),
    ]
]
CAM = {
    "/system/product": {"productName": "Simulated Cinema Camera", "softwareVersion": "demo mode"},
    "/transports/0/record": {"recording": False},
    "/video/iso": {"iso": 800},
    "/video/shutter": {"shutterAngle": 18000},
    "/video/whiteBalance": {"whiteBalance": 5600},
    "/video/whiteBalanceTint": {"whiteBalanceTint": 4},
    "/video/gain": {"gain": 0},
    "/lens/iris": {"apertureStop": 2.8, "normalised": 0.3},
    "/lens/focus": {"normalised": 0.42},
    "/lens/zoom": {"focalLength": 35},
    "/lens/focus/autoFocus": {"supported": True, "enabled": True, "mode": "TrackFace", "state": "Idle", "errors": []},
    "/lens/focus/autoFocus/description": {"supportedModes": ["OneShot", "Continuous", "TrackObject", "TrackFace"]},
    "/lens/focus/autoFocus/target": {"x": 0.44, "y": 0.28, "width": 0.12, "height": 0.2},
    "/system/supportedFormats": {"supportedFormats": FORMATS},
    "/system/format": {**{k: FORMATS[2][k] for k in ("recordResolution", "sensorResolution", "resolutionDescriptor")},
                       "codec": "BRaw:Q1", "frameRate": "23.98", "offSpeedEnabled": False, "offSpeedFrameRate": 60},
    "/system/dynamicRange": {"dynamicRange": "Film"},
    "/media/workingset": {"size": 2, "workingset": [
        {"activeDisk": True, "clipCount": 6, "deviceName": "nvme1", "index": 0, "remainingRecordTime": 9420,
         "remainingSpace": 604_000_000_000, "totalSpace": 1_024_000_000_000, "volume": "DEMO CARD"}, None]},
    "/transports/0/proxyRecording": {"enabled": True},
    "/transports/0/prerecord": {"duration": 0, "prerecording": False},
    "/transports/0/prerecord/auto": {"autoEnabled": False},
    "/transports/0/prerecord/maxDuration": {"maxDuration": 10},
    "/transports/0/timecode/source": {"source": "Timeline"},
    "/video/detailSharpening": {"enabled": False},
    "/video/detailSharpeningLevel": {"level": "Low"},
    "/system/supportedDynamicRanges": {"supportedDynamicRanges": ["Film", "ExtendedVideo", "Video"]},
}
STOPS = [1.4, 2, 2.8, 4, 5.6, 8, 11, 16]
DEMO_CLIPS = [("A001_12031702_C006.braw", 2_410_000_000, 1452, "20261203170255"),
              ("A001_12031655_C005.braw", 1_180_000_000, 710, "20261203165512"),
              ("A001_12031648_C004.braw", 3_620_000_000, 2181, "20261203164830"),
              ("A001_12031640_C003.braw", 640_000_000, 385, "20261203164011"),
              ("A001_12031633_C002.braw", 1_950_000_000, 1176, "20261203163342"),
              ("A001_12031625_C001.braw", 870_000_000, 524, "20261203162507")]
CAM["/clips"] = {"clips": [{"clipUniqueId": i + 1, "filePath": n, "fileSize": sz, "frameCount": fr,
                            "codecFormat": {"codec": "BRaw:Q1", "container": "BRAW"},
                            "videoFormat": {"width": 4096, "height": 2160, "frameRate": "23.98", "name": "4096x2160p23.98"}}
                           for i, (n, sz, fr, _) in enumerate(DEMO_CLIPS)]}


def demo_media_list(folder):
    if folder == "clips":
        files = [{"name": n, "path": "/nvme1/" + n, "size": sz, "modified": m} for n, sz, _, m in DEMO_CLIPS]
    elif folder == "proxies":
        files = [{"name": n.replace(".braw", ".mp4"), "path": "/nvme1/Proxy/" + n.replace(".braw", ".mp4"),
                  "size": sz // 60, "modified": m} for n, sz, _, m in DEMO_CLIPS]
    else:
        files = []
    return {"disk": "nvme1", "folder": folder, "files": files}


LUTS = {"displays": camcontrol.DISPLAYS, "disk": "CFE1",
        "enabled": {"LCD": True, "HDMI": True, "Viewfinder": False, "Stream": False},
        "luts": {"LCD": "Film to Rec709.cube", "HDMI": "Film to Rec709.cube", "Viewfinder": "", "Stream": ""},
        "card": ["Film to Rec709.cube", "Warm Day.cube", "Night Exterior.cube"]}


FOCUS_SPEED = 0.5  # normalised units per second, so focus moves take time like a real lens motor
focus_move = {"from": 0.42, "to": 0.42, "t0": 0.0}


def focus_now():
    m = focus_move
    if m["to"] == m["from"]:
        return m["to"]
    done = min(1.0, (time.time() - m["t0"]) * FOCUS_SPEED / abs(m["to"] - m["from"]))
    return round(m["from"] + (m["to"] - m["from"]) * done, 4)


def timecode():
    f = int((time.time() - START) * 24) + 1 * 3600 * 24  # starts at 01:00:00:00
    return f"{f // 86400:02}:{f // 1440 % 60:02}:{f // 24 % 60:02}:{f % 24:02}"


class FakeCamera(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.removeprefix("/control/api/v1")
        if p == "/transports/0/timecode":
            return self.reply({"display": timecode()})
        if p == "/lens/focus":
            CAM[p]["normalised"] = focus_now()
        if p in CAM:
            return self.reply(CAM[p])
        self.reply({"error": "not simulated"}, 404)

    def do_POST(self):
        p = self.path.removeprefix("/control/api/v1")
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n) if n else None
        if p in ("/transports/0/doStillCapture", "/transports/0/prerecord"):
            return self.reply({})
        self.reply({"error": "not simulated"}, 404)

    def do_PUT(self):
        p = self.path.removeprefix("/control/api/v1")
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        iris = CAM["/lens/iris"]
        if p == "/lens/iris":
            if "apertureStop" in body:
                iris.update(apertureStop=body["apertureStop"], normalised=STOPS.index(body["apertureStop"]) / 7
                            if body["apertureStop"] in STOPS else iris["normalised"])
            elif "adjustmentStep" in body:
                i = min(max(STOPS.index(iris["apertureStop"]) + body["adjustmentStep"], 0), 7)
                iris.update(apertureStop=STOPS[i], normalised=i / 7)
            elif "normalized" in body:
                i = round(body["normalized"] * 7)
                iris.update(apertureStop=STOPS[i], normalised=body["normalized"])
        elif p == "/lens/focus" and ("normalised" in body or "normalized" in body):
            focus_move.update({"from": focus_now(), "to": body.get("normalised", body.get("normalized")), "t0": time.time()})
        elif p == "/lens/focus/doAutoFocus" and "position" in body:
            x, y = body["position"]["x"], body["position"]["y"]
            CAM["/lens/focus/autoFocus/target"] = {"x": x - 0.06, "y": y - 0.1, "width": 0.12, "height": 0.2}
        elif p == "/lens/focus/autoFocus" and body.get("enabled") is False:
            CAM[p].update(enabled=False, mode="Disabled")
        elif p == "/video/whiteBalance/doAuto":
            CAM["/video/whiteBalance"]["whiteBalance"] = 5450
        elif p == "/system/format":
            f = next((f for f in FORMATS if f["recordResolution"] == body.get("recordResolution")), FORMATS[0])
            CAM[p].update(body, resolutionDescriptor=f["resolutionDescriptor"])
        elif p in CAM:
            CAM[p].update(body)
        self.reply({})


SHOWN_IP = "192.168.1.50"  # what the page shows instead of the simulator's local port


class DemoHandler(camcontrol.Handler):
    def route(self):
        if self.path in ("/_status", "/_discover", "/_setip"):
            self.read_body()
            return self.send_json({"ok": True, "ip": SHOWN_IP, "product": CAM["/system/product"], "demo": True})
        super().route()

    do_GET = do_PUT = do_POST = do_DELETE = route


def main():
    cam = ThreadingHTTPServer(("127.0.0.1", 0), FakeCamera)
    threading.Thread(target=cam.serve_forever, daemon=True).start()
    camcontrol.state.update(ip=f"127.0.0.1:{cam.server_port}", product=CAM["/system/product"])
    camcontrol.discover = lambda: True  # never look for, or remember, a real camera
    camcontrol.lut_state = lambda: LUTS
    camcontrol.lut_apply = lambda luts, enabled: (LUTS["luts"].update(luts), LUTS["enabled"].update(enabled))
    camcontrol.lut_upload = lambda name, data: LUTS["card"].append(name) or name
    camcontrol.media_list = demo_media_list

    url = f"http://127.0.0.1:{camcontrol.PORT}/"
    server = ThreadingHTTPServer(("127.0.0.1", camcontrol.PORT), DemoHandler)
    print(f"Demo running at {url} with a simulated camera  (Ctrl+C to quit)")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
