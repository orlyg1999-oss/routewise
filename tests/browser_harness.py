"""Runs a real screen (frontend/*.html with its own scripts) in a real headless browser, for the screen tests.

Nothing to install: it uses the Chrome, Edge or Chromium that is already on the computer (GitHub's machines have
Chrome). One browser serves the whole test module, and each test opens the screen in a fresh frame.
The page is served from a local address with two changes: `browser_harness.js` is loaded first, and Leaflet is
replaced by a small stand-in, so the tests need no internet. The API is either a fake one inside the page
(browser_harness.js) or, with `client=...`, the real application."""
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONT = HERE.parent / "frontend"
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}

# Opens each scenario in a new frame. `shared` outlives a reload of the frame, so a test can follow the screen
# through a page change.
RUNNER = """<!doctype html><meta charset="utf-8"><body><script>
(async () => {
  for (;;) {
    let job;
    try { job = await (await fetch("/__next")).json(); } catch (e) { return; }
    if (!job.url) continue;
    localStorage.clear();
    window.shared = {};
    document.body.innerHTML = "";
    const f = document.createElement("iframe");
    f.style = "width:400px;height:800px";
    f.src = job.url;
    document.body.append(f);
  }
})();
</script></body>"""


def find_browser():
    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"]
    paths = [os.environ.get("BROWSER_PATH")] + [shutil.which(n) for n in names]
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if os.environ.get(base):
            paths += [os.path.join(os.environ[base], *p) for p in
                      (("Google", "Chrome", "Application", "chrome.exe"), ("Microsoft", "Edge", "Application", "msedge.exe"))]
    paths += glob.glob("/Applications/*/Contents/MacOS/Google Chrome")
    return next((p for p in paths if p and os.path.isfile(p)), None)


class ScreenBrowser:
    def __init__(self, browser_path):
        self.job = None            # the scenario waiting to be opened
        self.script = ""           # the scenario's JavaScript, added to browser_harness.js
        self.client = None         # a TestClient: the real API instead of the fake one
        self.result = None
        self.has_job, self.has_result, self.api_lock = threading.Event(), threading.Event(), threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.profile = tempfile.mkdtemp(prefix="rw-browser-")
        args = [browser_path, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-extensions", "--disable-background-networking", "--disable-dev-shm-usage",
                "--remote-debugging-port=0", f"--user-data-dir={self.profile}"]
        if os.environ.get("CI"):
            args.append("--no-sandbox")   # throwaway CI machine, and only our own pages are opened
        self.process = subprocess.Popen(args + [f"http://127.0.0.1:{self.server.server_port}/__runner"],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def run(self, scenario, url="surveyor.html?surveyor=7&route=5", route=None, server=None, client=None, timeout=30):
        """Open `url`, run the JavaScript in `scenario`, and return what it passes to `report(...)`.
        `route` and `server` are what the fake API starts with."""
        self.client = client
        self.script = (f"(() => {{ const REAL_API = {json.dumps(client is not None)}; const ROUTE = {json.dumps(route)}; "
                       f"const SERVER = {json.dumps(server or {})};\n"
                       + (HERE / "browser_harness.js").read_text(encoding="utf-8")
                       + "\nstart(async () => {" + scenario + "\n}); })();")
        self.result = None
        self.has_result.clear()
        self.job = {"url": "/static/" + url}
        self.has_job.set()
        assert self.has_result.wait(timeout), "the screen did not finish the scenario in time"
        out = self.result
        assert "failed" not in out, out["failed"]
        assert out["errors"] == [], f"JavaScript errors on the screen: {out['errors']}"
        return out["value"]

    def close(self):
        self.has_job.set()
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.profile, ignore_errors=True)

    def _handler(browser):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body, kind="application/json", status=200):
                body = body.encode("utf-8") if isinstance(body, str) else body
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", kind + "; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass   # the frame was closed meanwhile

            def body(self):
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def real_api(self, method):
                data = self.body()
                if browser.client is None:
                    return self.reply("{}", status=404)
                with browser.api_lock:
                    r = browser.client.request(method, self.path, content=data,
                                               headers={"Content-Type": self.headers.get("Content-Type") or "application/json"})
                self.reply(r.content, status=r.status_code)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path.startswith("/api/"):
                    return self.real_api("GET")
                if path == "/__runner":
                    return self.reply(RUNNER, "text/html")
                if path == "/__next":
                    job = None
                    if browser.has_job.wait(5):
                        browser.has_job.clear()
                        job, browser.job = browser.job, None
                    return self.reply(json.dumps(job or {}))
                if path == "/__harness.js":
                    return self.reply(browser.script, "text/javascript")
                file = FRONT / path.removeprefix("/static/")
                if not path.startswith("/static/") or file.parent != FRONT or not file.is_file():
                    return self.reply("", "text/plain", 404)
                text = file.read_text(encoding="utf-8")
                if file.suffix == ".html":
                    text = re.sub(r'<(script src|link rel="stylesheet" href)="https://[^>]*>(</script>)?', "", text)
                    text = text.replace("<head>", '<head><script src="/__harness.js"></script>', 1)
                self.reply(text, TYPES.get(file.suffix, "text/plain"))

            def do_POST(self):
                if self.path == "/__result":
                    browser.result = json.loads(self.body())
                    self.reply("{}")
                    return browser.has_result.set()
                self.real_api("POST")

            # the manager screen also saves with PUT, PATCH and DELETE (weights, assignments, surveyors, rounds)
            def do_PUT(self):
                self.real_api("PUT")

            def do_PATCH(self):
                self.real_api("PATCH")

            def do_DELETE(self):
                self.real_api("DELETE")

        return Handler
