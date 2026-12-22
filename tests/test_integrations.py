import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "sidekick"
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
            self.assertIn("sidekick", data["mcpServers"])
            self.assertEqual(data["mcpServers"]["sidekick"]["env"]["SIDEKICK_HOST"], "claude")
            self.assertTrue((home / ".claude" / "skills" / "sidekick" / "SKILL.md").exists())
            rules_text = rules_file.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", rules_text)
            self.assertIn("<!-- sidekick:start -->", rules_text)

            status_after = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertTrue(status_after["claude"]["connected"])
            self.assertTrue(status_after["claude"]["skill_installed"])
            self.assertTrue(status_after["claude"]["rules_installed"])

            rem = integrations.remove_integration("claude", home)
            self.assertTrue(rem["ok"])
            data_after = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertIn("other-tool", data_after["mcpServers"])
            self.assertNotIn("sidekick", data_after["mcpServers"])
            self.assertFalse((home / ".claude" / "skills" / "sidekick" / "SKILL.md").exists())
            rules_after = rules_file.read_text(encoding="utf-8")
            self.assertIn("# My Personal Rules", rules_after)
            self.assertNotIn("<!-- sidekick:start -->", rules_after)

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
            self.assertIn("[mcp_servers.sidekick]", text)
            self.assertIn('SIDEKICK_HOST = "codex"', text)
            self.assertTrue((home / ".agents" / "skills" / "sidekick" / "SKILL.md").exists())
            agents_file = codex_dir / "AGENTS.md"
            self.assertTrue(agents_file.exists())
            self.assertIn("<!-- sidekick:start -->", agents_file.read_text(encoding="utf-8"))

            status_after = {i["id"]: i for i in integrations.get_integrations_status(home)}
            self.assertTrue(status_after["codex"]["connected"])
            self.assertTrue(status_after["codex"]["rules_installed"])

            rem = integrations.remove_integration("codex", home)
            self.assertTrue(rem["ok"])
            cleaned = cfg.read_text(encoding="utf-8")
            self.assertIn('model = "o4-mini"', cleaned)
            self.assertIn("[mcp_servers.other]", cleaned)
            self.assertNotIn("[mcp_servers.sidekick]", cleaned)
            self.assertFalse((home / ".agents" / "skills" / "sidekick" / "SKILL.md").exists())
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

    def test_antigravity_connect_installs_a_complete_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            plugin = home / ".gemini" / "config" / "plugins" / "sidekick"
            # What 1.6.0 left behind: only the server entry. Connecting again must repair it.
            plugin.mkdir(parents=True)
            (plugin / "mcp_config.json").write_text('{"mcpServers": {"sidekick": {}, "other": {}}}', encoding="utf-8")
            integrations.install_integration("antigravity", home)
            status = {i["id"]: i for i in integrations.get_integrations_status(home)}["antigravity"]
            self.assertTrue(status["connected"] and status["skill_installed"] and status["rules_installed"])
            self.assertEqual(json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))["name"], "sidekick")

            (plugin / "rules" / "mine.md").write_text("keep", encoding="utf-8")
            integrations.remove_integration("antigravity", home)
            left = sorted(p.relative_to(plugin).as_posix() for p in plugin.rglob("*") if p.is_file())
            self.assertEqual(left, ["mcp_config.json", "rules/mine.md"])
            servers = json.loads((plugin / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]
            self.assertEqual(list(servers), ["other"])

    def test_antigravity_leaves_a_full_checkout_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            plugin = home / ".gemini" / "config" / "plugins" / "sidekick"
            (plugin / ".git").mkdir(parents=True)
            (plugin / "plugin.json").write_text("{}", encoding="utf-8")
            integrations.install_integration("antigravity", home)
            integrations.remove_integration("antigravity", home)
            self.assertEqual((plugin / "plugin.json").read_text(encoding="utf-8"), "{}")

    def test_agents_get_console_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("python.exe", "pythonw.exe"):
                (Path(tmp) / name).touch()
            with mock.patch.object(integrations.sys, "executable", str(Path(tmp) / "pythonw.exe")):
                self.assertEqual(Path(integrations._python_cmd()).name, "python.exe")

    def test_marketplace_and_launchers_exist(self) -> None:
        mkt = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(mkt["name"], "sidekick")
        self.assertEqual(mkt["plugins"][0]["name"], "sidekick")
        self.assertTrue((ROOT / "Launch Dashboard.bat").exists())
        self.assertTrue((ROOT / "launch-dashboard.sh").exists())


if __name__ == "__main__":
    unittest.main()
