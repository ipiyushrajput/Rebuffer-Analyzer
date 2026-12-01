"""QA stubs: fixture channels and an OSB catalogue on one origin, SMS on :18099, a counter on :18098.

Run with the backend's interpreter: `backend/.venv/bin/python qa/stubs.py qa/out/stubs.json`.
Every token and key here is made up.
"""
import io, json, sys, threading, time, zipfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from tests.fixtures.server import FixtureServer, Route, build_simple_channel, build_demuxed_channel

origin = FixtureServer(); origin.start()
clean = build_simple_channel(origin, variant_count=2, segment_count=6, segment_duration=2.0)
# a second channel on the same origin under another prefix: its first segment is missing
broken_master = origin.url("master.m3u8").replace("master.m3u8", "broken/master.m3u8")
for path, route in list(origin.routes.items()):
    origin.routes["/broken" + path] = route
origin.add("broken/low-seg0.ts", Route(body=b"gone", status=404, content_type="text/plain"))

def zipped(channels):
    payload = {"rsp": {"stat": "ok", "providers": [{"provider_id": "P", "channel": channels}]}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("schedule.json", json.dumps(payload))
    return buf.getvalue()

chans = [
    {"service_id": "QA0000001", "name": "QA Clean Channel", "content": [{"content_uri": clean + "|COMPONENT=HLS", "drm": {}}]},
    {"service_id": "QA0000002", "name": "QA Broken Channel", "content": [{"content_uri": broken_master, "drm": {}}]},
    {"service_id": "QA0000003", "name": "QA Protected Channel", "content": [{"content_uri": "https://drm.example.test/x.m3u8", "drm": {"type": "widevine", "license_url": "https://lic.example.test"}}]},
] + [{"service_id": f"QA9{i:06d}", "name": f"Filler {i}", "content": [{"content_uri": f"https://cdn.example.test/{i}.m3u8", "drm": {}}]} for i in range(230)]
origin.add("sas/dummy/atoken", Route(body=json.dumps({"rsp": "ok", "atoken": {"value": "QA-FAKE-TOKEN", "expired": "2099-01-01T00:00:00Z"}}).encode(), content_type="application/json"))
for region in ("us", "eu"):
    origin.add(f"{region}/all_content_list", Route(body=json.dumps({"rsp": {"stat": "ok", "schedule_url": [{"starttime": "2026-12-01T00:00:00Z", "url": origin.url(f"zips/{region}.zip")}]}}).encode(), content_type="application/json"))
    origin.add(f"zips/{region}.zip", Route(body=zipped(chans), content_type="application/zip"))

class SMS(BaseHTTPRequestHandler):
    calls = 0
    def log_message(self, *a): pass
    def do_GET(self):
        body = b"<html><body>SMS sign-in page (QA stub)</body></html>"
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        SMS.calls += 1
        length = int(self.headers.get("Content-Length") or 0); self.rfile.read(length)
        cookie = self.headers.get("Cookie", ""); token = self.headers.get("X-Access-Token", "")
        ok = "cnamet=qa-good" in cookie and token.startswith("qa-good") and self.headers.get("Menu") == "Login"
        body = json.dumps({"UserData": {"userId": 1, "knoxId": "qa.tester"}, "Status": "Pass"} if ok else {"Status": "Fail"}).encode()
        self.send_response(200 if ok else 403); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_HEAD(self): self.do_GET()

sms = ThreadingHTTPServer(("127.0.0.1", 18099), SMS)
threading.Thread(target=sms.serve_forever, daemon=True).start()

class Count(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = json.dumps({"sms_calls": SMS.calls, "origin_requests": len(origin.request_log)}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
counter = ThreadingHTTPServer(("127.0.0.1", 18098), Count)
threading.Thread(target=counter.serve_forever, daemon=True).start()

json.dump({"origin": origin.base_url, "clean": clean, "broken": broken_master,
           "token_url": origin.url("sas/dummy/atoken"), "us": origin.url("us/all_content_list"), "eu": origin.url("eu/all_content_list")},
          open(sys.argv[1], "w"))
print("stubs up", origin.base_url, flush=True)
while True: time.sleep(3600)
