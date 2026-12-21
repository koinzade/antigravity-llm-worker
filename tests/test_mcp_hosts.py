import json
import os
import subprocess
import sys
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "llm-worker"
sys.path.insert(0, str(SKILL_DIR))

import dashboard  # noqa: E402
import mcp_server  # noqa: E402

CORE_TOOL_NAMES = [
    "worker_dashboard",
    "worker_status",
    "worker_set_mode",
    "worker_ask",
    "worker_edit",
]


class TestMultiHostMcp(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_host = os.environ.get("LLM_WORKER_HOST")
        self._orig_no_browser = os.environ.get("LLM_WORKER_NO_BROWSER")
        self._orig_detected = mcp_server._DETECTED_HOST
        os.environ["LLM_WORKER_NO_BROWSER"] = "1"
        mcp_server._DETECTED_HOST = None

    def tearDown(self) -> None:
        dashboard.stop_background_server()
        mcp_server._DETECTED_HOST = self._orig_detected
        if self._orig_host is None:
            os.environ.pop("LLM_WORKER_HOST", None)
        else:
            os.environ["LLM_WORKER_HOST"] = self._orig_host
        if self._orig_no_browser is None:
            os.environ.pop("LLM_WORKER_NO_BROWSER", None)
        else:
            os.environ["LLM_WORKER_NO_BROWSER"] = self._orig_no_browser

    def test_host_auto_detection(self) -> None:
        self.assertEqual(mcp_server._detect_host_from_client_info({"name": "claude-code"}), "claude")
        self.assertEqual(mcp_server._detect_host_from_client_info({"name": "OpenAI Codex CLI"}), "codex")
        self.assertEqual(mcp_server._detect_host_from_client_info({"name": "Antigravity"}), "antigravity")
        self.assertEqual(mcp_server._detect_host_from_client_info({"name": "some-other-client"}), "generic")

    def test_antigravity_exposes_all_tools(self) -> None:
        os.environ["LLM_WORKER_HOST"] = "antigravity"
        tools = mcp_server._get_visible_tools()
        names = [t["name"] for t in tools]
        for core in CORE_TOOL_NAMES:
            self.assertIn(core, names)
        self.assertIn("worker_app_save_provider", names)
        self.assertGreater(len(tools), len(CORE_TOOL_NAMES))

    def test_claude_and_codex_hide_app_only_tools(self) -> None:
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                os.environ["LLM_WORKER_HOST"] = host
                tools = mcp_server._get_visible_tools()
                names = [t["name"] for t in tools]
                self.assertEqual(names, CORE_TOOL_NAMES)
                dash_tool = tools[0]
                self.assertNotIn("_meta", dash_tool)
                self.assertIn("open_browser", dash_tool["inputSchema"]["properties"])

    def test_dashboard_starts_local_web_server_for_claude_and_codex(self) -> None:
        os.environ["LLM_WORKER_HOST"] = "claude"
        res1 = mcp_server.handle_tool_call("worker_dashboard", {"open_browser": False})
        self.assertFalse(res1["isError"])
        url = res1["structuredContent"]["dashboard_url"]
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertIn(url, res1["content"][0]["text"])

        # Verify HTTP server responds on both / and /api/status
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("Sidekick", html)

        with urllib.request.urlopen(f"{url}/api/status", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            payload = json.loads(resp.read().decode("utf-8"))
            self.assertIn("enabled", payload)

        # Second call reuses the same running server
        res2 = mcp_server.handle_tool_call("worker_dashboard", {"open_browser": False})
        self.assertEqual(res2["structuredContent"]["dashboard_url"], url)

    def test_stdio_mcp_subprocess_for_codex(self) -> None:
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["LLM_WORKER_HOST"] = "auto"

        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "codex-cli"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
        ]
        stdin_data = "\n".join(json.dumps(m) for m in messages) + "\n"
        proc = subprocess.run(
            [sys.executable, str(SKILL_DIR / "mcp_server.py")],
            input=stdin_data,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
            check=True,
        )
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(replies), 3)
        tool_names = [t["name"] for t in replies[1]["result"]["tools"]]
        self.assertEqual(tool_names, CORE_TOOL_NAMES)
        self.assertEqual(replies[2]["result"]["resources"], [])

    def test_adapter_manifests_valid(self) -> None:
        claude_manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_manifest["name"], "llm-worker")
        self.assertEqual(claude_manifest["mcpServers"], "./.mcp.json")

        claude_mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
        srv = claude_mcp["mcpServers"]["llm-worker"]
        self.assertIn("${CLAUDE_PLUGIN_ROOT}", srv["args"][0])
        self.assertEqual(srv["env"]["LLM_WORKER_HOST"], "claude")

        codex_toml = (ROOT / "adapters" / "codex" / "config.toml.example").read_text(encoding="utf-8")
        try:
            import tomllib  # Python 3.11+
            parsed = tomllib.loads(codex_toml)
            self.assertIn("llm-worker", parsed["mcp_servers"])
            self.assertEqual(parsed["mcp_servers"]["llm-worker"]["env"]["LLM_WORKER_HOST"], "codex")
        except ImportError:
            self.assertIn("[mcp_servers.llm-worker]", codex_toml)

    def test_worker_edit_patch_hint_and_error_guidance(self) -> None:
        os.environ["LLM_WORKER_HOST"] = "claude"
        tools = {t["name"]: t for t in mcp_server._get_visible_tools()}
        self.assertIn("patch=true", tools["worker_edit"]["description"])
        self.assertIn("complete this task directly", mcp_server._format_worker_error({"enabled": False}, "disabled"))
        self.assertIn("Retry at most once", mcp_server._format_worker_error({"enabled": True}, "timeout"))


if __name__ == "__main__":
    unittest.main()
