"""Pages of a script connected over CDP, in the mode used on machines with no screen."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from stealthmaven_desktop.child import leave_client_pages_alone, wait_until_closed

CLIENT = """
import json, sys
from patchright.sync_api import sync_playwright
with sync_playwright() as pw:
    context = pw.chromium.connect_over_cdp(sys.argv[1]).contexts[0]
    versions = []
    for n in range(4):
        page = context.new_page()
        page.goto(sys.argv[2] + "?n=%d" % n, timeout=8000)
        versions.append(page.evaluate('''async () => {
            await new Promise(r => setTimeout(r, 800));
            const h = await navigator.userAgentData.getHighEntropyValues(["fullVersionList"]);
            return h.fullVersionList.length;
        }'''))
        page.close()
    print(json.dumps(versions))
"""


def test_a_scripts_pages_load_once_and_carry_client_hints(tmp_path, monkeypatch):
    from stealthmaven import launch

    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    loads = []

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            if "?n=" in self.path:
                loads.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>ok</p>")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    with launch(lookup=False, cdp_port=0, screen=(1920, 1080)) as browser:
        leave_client_pages_alone(browser)
        stop = tmp_path / "stop"
        cmd = [sys.executable, "-c", CLIENT, browser.cdp_websocket, url]
        client = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def finish():
            try:
                client.wait(40)
            except subprocess.TimeoutExpired:
                client.kill()
            stop.write_text("1")

        threading.Thread(target=finish).start()
        wait_until_closed(browser.context, stop)
    out, err = client.communicate()
    server.shutdown()
    assert client.returncode == 0, err[-300:]
    assert loads == ["/?n=0", "/?n=1", "/?n=2", "/?n=3"]
    assert all(json.loads(out)), out
