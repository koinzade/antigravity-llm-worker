import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = PLUGIN_ROOT / "skills" / "sidekick"
sys.path.insert(0, str(SKILL_DIR))

import worker  # noqa: E402
import dashboard  # noqa: E402
import mcp_server  # noqa: E402


class TestWorkerCore(unittest.TestCase):
    def test_atomic_save_and_load_config(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            sample = {"enabled": True, "default_profile": "coder", "providers": {}, "profiles": {}}
            saved = worker.save_config(sample, explicit_path=str(cfg_path))
            self.assertEqual(saved, cfg_path)
            loaded, lp = worker.load_config(str(cfg_path))
            self.assertEqual(lp, cfg_path)
            self.assertEqual(loaded["default_profile"], "coder")

    def test_patch_blocks_preserves_crlf(self):
        original = "line1\r\nline2\r\nline3\r\n"
        blocks = [("line2", "LINE_TWO")]
        updated, count = worker.apply_patch_blocks(original, blocks)
        self.assertEqual(count, 1)
        self.assertEqual(updated, "line1\r\nLINE_TWO\r\nline3\r\n")

    def test_patch_blocks_missing_raises(self):
        with self.assertRaises(ValueError):
            worker.apply_patch_blocks("hello\nworld\n", [("missing", "x")])

    def test_reasoning_effort_resolution(self):
        self.assertEqual(worker.resolve_reasoning_effort("auto", "write a helper", "app.py", False), "none")
        self.assertEqual(worker.resolve_reasoning_effort("auto", "security audit this file", None, False), "medium")
        self.assertEqual(worker.resolve_reasoning_effort("high", "write a helper", "app.py", False), "high")

    def test_build_payload_reasoning_providers(self):
        p_or = worker.build_payload("m", "s", "u", 0.2, 100, "openrouter", "medium")
        self.assertEqual(p_or["reasoning"], {"effort": "medium"})
        p_oa = worker.build_payload("o4-mini", "s", "u", 0.2, 100, "openai", "low")
        self.assertEqual(p_oa["reasoning_effort"], "low")

    def test_estimate_cost_fallback(self):
        cost, est = worker.estimate_cost("openrouter", "deepseek/deepseek-v4.1-flash-1214", 1000, 1000, 0.005)
        self.assertEqual(cost, 0.005)
        self.assertFalse(est)

        cost2, est2 = worker.estimate_cost("openai", "gpt-4o-mini", 1_000_000, 1_000_000, None)
        self.assertAlmostEqual(cost2, 0.75, places=4)
        self.assertTrue(est2)

        cost3, est3 = worker.estimate_cost("ollama", "qwen2.5-coder:7b", 5000, 5000, None)
        self.assertEqual(cost3, 0.0)
        self.assertFalse(est3)


class TestDashboardAndSecurity(unittest.TestCase):
    def test_collect_stats_cache_and_clear(self):
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "usage.jsonl"
            rec = {
                "ts": "2026-12-21T00:00:00+00:00",
                "provider": "openrouter",
                "model": "deepseek/test",
                "prompt_tokens": 100,
                "completion_tokens": 200,
                "cost": 0.001,
                "elapsed_s": 2.0,
                "wrote_file": True,
            }
            worker.log_usage_entry(True, rec, log_path=log_p)
            s1 = dashboard.collect_stats(log_p)
            s2 = dashboard.collect_stats(log_p)
            self.assertEqual(s1["total_calls"], 1)
            self.assertEqual(s1["total_tokens"], 300)
            self.assertIs(s1, s2)  # cache hit
            self.assertTrue(dashboard.clear_usage_logs(log_p))
            s3 = dashboard.collect_stats(log_p)
            self.assertEqual(s3["total_calls"], 0)

    def test_zip_slip_blocked(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.txt", "pwned")
        buf.seek(0)
        with tempfile.TemporaryDirectory() as td:
            with zipfile.ZipFile(buf, "r") as zf:
                with self.assertRaises(ValueError):
                    mcp_server._safe_extract_zip(zf, Path(td))

    def test_sidekick_edit_allows_creating_new_file(self):
        with tempfile.TemporaryDirectory() as td:
            new_file = Path(td) / "brand_new.py"
            fake_res = {
                "ok": True,
                "provider": "openrouter",
                "model": "test-model",
                "elapsed_s": 0.5,
                "applied_blocks": 0,
                "warning": "",
                "diff": "+print('hi')\n",
            }
            with mock.patch.object(worker, "run_task", return_value=fake_res) as mocked:
                out = mcp_server.handle_tool_call("sidekick_edit", {"write_path": str(new_file), "prompt": "Create file"})
                self.assertFalse(out["isError"])
                _, kwargs = mocked.call_args
                self.assertEqual(kwargs["files"], [])


if __name__ == "__main__":
    unittest.main()
