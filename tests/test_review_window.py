"""A profile used by hand, in a real window: downloads, questions and logins."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stealthmaven import launch
from stealthmaven_desktop.child import at_a_screen, hand_over, save_download

pytestmark = pytest.mark.skipif(not at_a_screen(), reason="needs a desktop")


@pytest.fixture
def url():
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if self.path == "/file":
                self.send_header("Content-Disposition", "attachment; filename=report.csv")
                body = b"a,b"
            else:
                self.send_header("Set-Cookie", "login=1")
                self.send_header("Content-Type", "text/html")
                body = f"<title>{self.headers.get('Cookie', 'none')}</title>".encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_files_questions_and_session_logins_belong_to_the_person(tmp_path, monkeypatch, url):
    monkeypatch.setenv("STEALTHMAVEN_HOME", str(tmp_path))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    prefs = tmp_path / "profiles" / "p" / "user-data" / "Default" / "Preferences"
    prefs.parent.mkdir(parents=True)
    prefs.write_text(json.dumps({"download": {"default_directory": str(downloads)}}))
    options = {"profile": "p", "lookup": False, "args": ["--restore-last-session"]}

    with launch(**options) as browser:
        hand_over(browser.context, chromium=True)
        page = browser.context.new_page()
        page.goto(url)
        assert page.title() == "none"
        with pytest.raises(Exception, match="Download is starting"):
            page.goto(url + "/file")
        for _ in range(100):  # it has another name until it is whole
            if (downloads / "report.csv").exists():
                break
            page.wait_for_timeout(100)
        assert [f.name for f in downloads.iterdir()] == ["report.csv"]
        asked = []
        browser.context.on("dialog", lambda dialog: asked.append(dialog))
        page.goto(url)
        page.evaluate("setTimeout(() => { document.title = 'said ' + confirm('Delete?') }, 0)")
        page.wait_for_timeout(1000)
        asked[0].accept()  # the person's click; it was still waiting for one
        page.wait_for_timeout(300)
        assert page.title() == "said true"
    with launch(**options) as browser:
        page = browser.context.new_page()
        page.goto(url)
        assert page.title() == "login=1"


def test_a_saved_download_does_not_replace_a_file(tmp_path, monkeypatch):
    from stealthmaven_desktop import child

    monkeypatch.setattr(child, "downloads_folder", lambda: tmp_path)
    (tmp_path / "a.csv").write_text("old")

    class Download:
        suggested_filename = "../a.csv"

        def save_as(self, path):
            path.write_text("new")

    save_download(Download())
    assert (tmp_path / "a.csv").read_text() == "old"
    assert (tmp_path / "a (1).csv").read_text() == "new"
