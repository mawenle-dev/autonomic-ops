"""Sync/publisher guards: main-only, internal files excluded, tags immutable.

`tools/github_sync.py` updates main only and refuses `--tag`; internal paths
are excluded from the tree it uploads.
"""
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import github_sync  # noqa: E402


class TestSyncGuards(unittest.TestCase):
    def test_internal_paths_are_excluded(self):
        for p in ("config/account.json", "audit-report.json",
                  "release/receipts/1.0.1.json", "release/versions.yaml",
                  "docs/human/internal.md", ".secrets/github_token"):
            self.assertTrue(github_sync._is_internal(p), p)
        for p in ("README.md", "src/autonomic/executor.py", "docs/QUICKSTART.md"):
            self.assertFalse(github_sync._is_internal(p), p)

    def test_tag_option_is_refused_before_any_network_call(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "github_sync.py"),
                            "--tag", "v1.0.1"], capture_output=True, text=True, timeout=20)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("immutable", (p.stdout + p.stderr).lower())
        self.assertNotIn("main 6111", p.stdout)   # no sync happened

    def test_publish_helper_rejects_non_docs_asset(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "publish_release.py"),
                            "--version", "1.0.1", "--asset", "AO-Studio-portable-1.0.1.zip"],
                           capture_output=True, text=True, timeout=20)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("refused", p.stdout)


if __name__ == "__main__":
    unittest.main()
