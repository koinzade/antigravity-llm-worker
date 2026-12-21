import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "llm-worker"
sys.path.insert(0, str(SKILL_DIR))

import integrations  # noqa: E402


class TestIntegrations(unittest.TestCase):
    def test_claude_install_preserves_other_servers_and_removes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / ".claude.json"
            cfg.write_text(
                json.dumps({"theme": "dark", "mcpServers": {"other-tool": {"command": "node"}}}),
                encoding="utf-8",
            )

            status_before = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertFalse(status_before["claude"]["connected"])
            self.assertTrue(status_before["claude"]["detected"])

            claude_dir = home / ".claude"
            claude_dir.mkdir()
            rules_file = claude_dir / "CLAUDE.md"
            rules_file.write_text("# My Personal Rules\n- Keep answers short.\n", encoding="utf-8")

            res = integrations.install_integration("claude", home)
            self.assertTrue(res["ok"])

            data = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(data["theme"], "dark")
            self.assertIn("other-tool", data["mcpServers"])
            self.assertIn("llm-worker", data["mcpServers"])
            self.assertEqual(data["mcpServers"]["llm-worker"]["env"]["LLM_WORKER_HOST"], "claude")
            self.assertTrue((home / ".claude" / "skills" / "llm-worker" / "SKILL.md").exists())
            rules_text = rules_file.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", rules_text)
            self.assertIn("<!-- llm-worker:start -->", rules_text)

            status_after = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertTrue(status_after["claude"]["connected"])
            self.assertTrue(status_after["claude"]["skill_installed"])
            self.assertTrue(status_after["claude"]["rules_installed"])

            rem = integrations.remove_integration("claude", home)
            self.assertTrue(rem["ok"])
            data_after = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertIn("other-tool", data_after["mcpServers"])
            self.assertNotIn("llm-worker", data_after["mcpServers"])
            self.assertFalse((home / ".claude" / "skills" / "llm-worker" / "SKILL.md").exists())
            rules_after = rules_file.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", rules_after)
            self.assertNotIn("<!-- llm-worker:start -->", rules_after)

    def test_codex_install_preserves_existing_toml_and_removes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            codex_dir = home / ".codex"
            codex_dir.mkdir()
            cfg = codex_dir / "config.toml"
            cfg.write_text(
                'model = "o4-mini"\n\n[mcp_servers.other]\ncommand = "npx"\n',
                encoding="utf-8",
            )

            res = integrations.install_integration("codex", home)
            self.assertTrue(res["ok"])

            text = cfg.read_text(encoding="utf-8")
            self.assertIn('model = "o4-mini"', text)
            self.assertIn("[mcp_servers.other]", text)
            self.assertIn("[mcp_servers.llm-worker]", text)
            self.assertIn('LLM_WORKER_HOST = "codex"', text)
            self.assertTrue((home / ".agents" / "skills" / "llm-worker" / "SKILL.md").exists())
            agents_file = codex_dir / "AGENTS.md"
            self.assertTrue(agents_file.exists())
            self.assertIn("<!-- llm-worker:start -->", agents_file.read_text(encoding="utf-8"))

            status_after = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertTrue(status_after["codex"]["connected"])
            self.assertTrue(status_after["codex"]["rules_installed"])

            rem = integrations.remove_integration("codex", home)
            self.assertTrue(rem["ok"])
            cleaned = cfg.read_text(encoding="utf-8")
            self.assertIn('model = "o4-mini"', cleaned)
            self.assertIn("[mcp_servers.other]", cleaned)
            self.assertNotIn("[mcp_servers.llm-worker]", cleaned)
            self.assertFalse((home / ".agents" / "skills" / "llm-worker" / "SKILL.md").exists())
            self.assertFalse(agents_file.exists())

    def test_antigravity_install_and_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            res = integrations.install_integration("antigravity", home)
            self.assertTrue(res["ok"])
            status = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertTrue(status["antigravity"]["connected"])

            rem = integrations.remove_integration("antigravity", home)
            self.assertTrue(rem["ok"])
            status2 = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertFalse(status2["antigravity"]["connected"])

    def test_marketplace_and_launchers_exist(self) -> None:
        mkt = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(mkt["name"], "llm-worker")
        self.assertEqual(mkt["plugins"][0]["name"], "llm-worker")
        self.assertTrue((ROOT / "Launch Dashboard.bat").exists())
        self.assertTrue((ROOT / "launch-dashboard.sh").exists())


if __name__ == "__main__":
    unittest.main()
