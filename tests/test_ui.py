import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "sidekick"))

import dashboard  # noqa: E402
import mcp_server  # noqa: E402


def _config() -> dict:
    return {
        "enabled": True,
        "default_provider": "a",
        "default_profile": "",
        "fallback_chain": ["a", "b"],
        "providers": {
            "a": {"base_url": "http://x/v1", "model": "m1"},
            "b": {"base_url": "http://y/v1", "model": "m2"},
        },
        "profiles": {"p": {"provider": "a", "model": "m1"}},
    }


class TestSharedUi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg_path = Path(self._tmp.name) / "config.json"
        self.cfg_path.write_text(json.dumps(_config()), encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"SIDEKICK_CONFIG": str(self.cfg_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _saved(self) -> dict:
        return json.loads(self.cfg_path.read_text(encoding="utf-8"))

    def _post(self, path: str, body: dict) -> dict:
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}{path}",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()

    def test_each_host_gets_its_own_transport(self) -> None:
        self.assertIn('data-host="web"', dashboard.DASHBOARD_HTML.split(">", 2)[1])
        self.assertIn('data-host="mcp"', mcp_server.MCP_APP_HTML.split(">", 2)[1])
        for html in (dashboard.DASHBOARD_HTML, mcp_server.MCP_APP_HTML):
            self.assertNotIn("__SIDEKICK_HOST__", html)

    def test_ui_is_self_contained(self) -> None:
        self.assertIsNone(re.search(r"<(?:script|link|img)[^>]+(?:src|href)=", dashboard.DASHBOARD_HTML))

    def test_every_panel_tool_is_registered(self) -> None:
        used = set(re.findall(r'tool\("(\w+)"', mcp_server.MCP_APP_HTML))
        self.assertTrue(used)
        self.assertLessEqual(used, {t["name"] for t in mcp_server.TOOLS})

    def test_removing_a_backup_keeps_the_active_model(self) -> None:
        self._post("/api/provider/delete", {"name": "b"})
        self.assertEqual(self._saved()["default_profile"], "")
        self.cfg_path.write_text(json.dumps(_config()), encoding="utf-8")
        mcp_server.handle_tool_call("sidekick_app_delete_provider", {"name": "b"})
        self.assertEqual(self._saved()["default_profile"], "")

    def test_panel_model_change_reaches_profiles(self) -> None:
        mcp_server.handle_tool_call("sidekick_set_mode", {"provider": "a", "model": "new"})
        self.assertEqual(self._saved()["profiles"]["p"]["model"], "new")

    def test_model_search_looks_past_the_first_page(self) -> None:
        models = [(f"m-{i}", "") for i in range(150)] + [("zeta", "")]
        with mock.patch.object(mcp_server.worker, "fetch_models", return_value=models):
            res = mcp_server.handle_tool_call("sidekick_app_fetch_models", {"provider": "a", "q": "ZETA"})
            web = self._post("/api/models/preview", {"base_url": "http://x/v1", "q": "ZETA"})
        self.assertEqual(res["structuredContent"]["models"], [("zeta", "")])
        self.assertEqual(web["models"], [["zeta", ""]])

    def test_pasted_key_is_never_taken_for_a_variable_name(self) -> None:
        self._post("/api/provider/add", {"name": "groq", "base_url": "http://z/v1", "model": "m", "api_key_env": "gsk_abc123"})
        entry = self._saved()["providers"]["groq"]
        self.assertEqual((entry["api_key"], entry["api_key_env"]), ("gsk_abc123", ""))
        self.assertNotIn("gsk_abc123", json.dumps(dashboard.build_status_payload()["providers"]))
        self.assertTrue(dashboard.worker.is_env_var_name("GROQ_API_KEY"))

    def test_web_can_clear_history(self) -> None:
        with mock.patch.object(dashboard, "clear_usage_logs", return_value=True) as clear:
            self.assertTrue(self._post("/api/logs/clear", {})["ok"])
        clear.assert_called_once()


if __name__ == "__main__":
    unittest.main()
