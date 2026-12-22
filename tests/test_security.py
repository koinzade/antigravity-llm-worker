import http.client
import http.server
import json
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "sidekick"
sys.path.insert(0, str(SKILL_DIR))

import dashboard  # noqa: E402
import mcp_server  # noqa: E402

JSON_TYPE = "application/json"
DEFAULT_ZIP = f"https://github.com/{mcp_server.GITHUB_REPO}/archive/refs/heads/main.zip"


class TestRequestChecks(unittest.TestCase):
    def setUp(self) -> None:
        # Never read or write the user's config, and never run a real update.
        for target, attr, kwargs in (
            (dashboard.worker, "load_config", {"return_value": ({"enabled": True}, Path("unused.json"))}),
            (dashboard.worker, "save_config", {}),
            (mcp_server, "_apply_github_update", {"return_value": {"ok": True}}),
        ):
            patcher = mock.patch.object(target, attr, **kwargs)
            setattr(self, attr.strip("_"), patcher.start())
            self.addCleanup(patcher.stop)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        self.port = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, host=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        all_headers = {k.replace("_", "-"): v for k, v in headers.items()}
        all_headers["Host"] = host or f"127.0.0.1:{self.port}"
        conn.request(method, path, body=body, headers=all_headers)
        resp = conn.getresponse()
        resp.read()
        return resp.status

    def toggle(self, content_type=JSON_TYPE, **kwargs):
        return self.request(
            "POST", "/api/toggle", json.dumps({"enabled": False}), Content_Type=content_type, **kwargs
        )

    def test_json_post_without_origin_is_accepted(self) -> None:
        self.assertEqual(self.toggle(), 200)
        self.assertEqual(self.toggle(content_type="application/json; charset=utf-8"), 200)
        self.assertEqual(self.save_config.call_count, 2)

    def test_own_origins_are_accepted(self) -> None:
        for name in ("127.0.0.1", "localhost"):
            host = f"{name}:{self.port}"
            self.assertEqual(self.toggle(host=host, Origin=f"http://{host}"), 200)

    def test_foreign_origin_is_rejected(self) -> None:
        for origin in (
            "https://evil.example",
            "null",
            "",
            f"http://127.0.0.1:{self.port + 1}",
            f"https://127.0.0.1:{self.port}",
            f"http://127.0.0.1:{self.port}.evil.example",
        ):
            with self.subTest(origin=origin):
                self.assertEqual(self.toggle(Origin=origin), 403)
        self.save_config.assert_not_called()

    def test_foreign_host_is_rejected(self) -> None:
        for host in (f"evil.example:{self.port}", "127.0.0.1", f"localhost:{self.port + 1}"):
            with self.subTest(host=host):
                self.assertEqual(self.toggle(host=host), 403)
                self.assertEqual(self.request("GET", "/", host=host), 403)
                self.assertEqual(self.request("GET", "/api/status", host=host), 403)
        self.save_config.assert_not_called()

    def test_own_host_get_is_accepted(self) -> None:
        self.assertEqual(self.request("GET", "/", host=f"localhost:{self.port}"), 200)

    def test_non_json_post_is_rejected(self) -> None:
        for content_type in ("text/plain", "application/x-www-form-urlencoded", "text/plain; a=application/json"):
            with self.subTest(content_type=content_type):
                self.assertEqual(self.toggle(content_type=content_type), 415)
        self.assertEqual(self.request("POST", "/api/toggle", "{}"), 415)  # no Content-Type at all
        self.save_config.assert_not_called()

    def test_cross_site_update_never_reaches_updater(self) -> None:
        body = json.dumps({"zipball_url": "https://github.com/evil/repo/archive/refs/heads/main.zip"})
        status = self.request(
            "POST", "/api/update/apply", body, Content_Type="text/plain", Origin="https://evil.example"
        )
        self.assertEqual(status, 403)
        self.apply_github_update.assert_not_called()


class TestUpdateUrl(unittest.TestCase):
    def requested_url(self, url):
        """Return the URL the updater would download; the download itself always fails."""
        with mock.patch.object(
            mcp_server.urllib.request, "urlopen", side_effect=urllib.error.URLError("blocked by test")
        ) as urlopen:
            self.assertFalse(mcp_server._apply_github_update(url)["ok"])
        urlopen.assert_called_once()
        return urlopen.call_args.args[0].full_url

    def test_own_archives_are_kept(self) -> None:
        repo = mcp_server.GITHUB_REPO
        for url in (
            f"https://api.github.com/repos/{repo}/zipball/v1.5.0",
            f"https://api.github.com/repos/{repo}/zipball/refs/tags/v1.5.0",
            f"https://github.com/{repo}/archive/refs/tags/v1.5.0.zip",
            DEFAULT_ZIP,
        ):
            with self.subTest(url=url):
                self.assertEqual(self.requested_url(url), url)

    def test_other_urls_fall_back_to_default(self) -> None:
        repo = mcp_server.GITHUB_REPO
        for url in (
            "https://github.com/evil/repo/archive/refs/heads/main.zip",
            "https://api.github.com/repos/evil/repo/zipball/v9.9.9",
            f"https://github.com/{repo}-evil/archive/refs/heads/main.zip",
            f"https://github.com/{repo}/../../evil/repo/archive/refs/heads/main.zip",
            f"https://github.com/{repo}/%2e%2e/%2e%2e/evil/repo/archive/refs/heads/main.zip",
            f"https://github.com@evil.example/{repo}/archive/refs/heads/main.zip",
            f"http://github.com/{repo}/archive/refs/heads/main.zip",
            # Outsiders' code that GitHub serves under this repo's own path:
            f"https://github.com/{repo}/archive/refs/pull/1/head.zip",
            f"https://api.github.com/repos/{repo}/zipball/refs/pull/1/head",
            f"https://api.github.com/repos/{repo}/zipball/{'0123456789' * 4}",
            f"https://github.com/{repo}/archive/{'a1' * 20}.zip",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.requested_url(url), DEFAULT_ZIP)


if __name__ == "__main__":
    unittest.main()
