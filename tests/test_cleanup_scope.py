"""Cleanup scope honesty: an out-of-scope root is a refusal, not a green no-op.

`chat '清理 <root>'` must fail, naming the rejected root and the allowed roots,
when <root> is outside policy.cleanup_paths; reporting `succeeded` with
`nothing to clean (scanned=0)` while files remain on disk is not a valid outcome.
"""
import logging
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from autonomic.backup import BackupManager  # noqa: E402
from autonomic.executor import _do_cleanup  # noqa: E402
from autonomic.models import ActionRequest  # noqa: E402


class _Policy:
    def __init__(self, cleanup_paths):
        # Realpath both sides so Windows 8.3 short names (ADMINI~1) do not make
        # a valid in-scope path look outside the policy scope.
        self.cleanup_paths = [os.path.realpath(os.path.abspath(p)) for p in cleanup_paths]

    def in_cleanup_scope(self, path):
        real = os.path.realpath(os.path.abspath(path))
        return any(real == r or real.startswith(r.rstrip(os.sep) + os.sep)
                   for r in self.cleanup_paths)


class _Cfg:
    def __init__(self, data):
        self._d = data

    def get(self, key, default=None):
        node = self._d
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


class _Ctx:
    def __init__(self, tmp, cleanup_paths, backup_dir):
        self.policy = _Policy(cleanup_paths)
        self.config = _Cfg({
            "policy": {
                "cleanup_paths": cleanup_paths,
                "cleanup_min_age_hours": 1,
                "cleanup_max_files": 100,
                "cleanup_max_bytes": 10 * 1024 * 1024,
                "cleanup_cross_device": False,
            }
        })
        self.backup = BackupManager(_Cfg({
            "backup": {
                "dir": backup_dir,
                "enabled": True,
                "max_file_bytes": 10 * 1024 * 1024,
                "max_total_bytes": 100 * 1024 * 1024,
            }
        }))
        self.log = logging.getLogger("test.cleanup.scope")
        self.dry_run = False


class TestCleanupScope(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ao_scope_")
        self.inside = os.path.join(self.tmp, "inside")
        self.outside = os.path.join(self.tmp, "outside")
        self.vault = os.path.join(self.tmp, "vault")
        for d in (self.inside, self.outside):
            os.makedirs(d)
        for d in (self.inside, self.outside):
            p = os.path.join(d, "old.log")
            with open(p, "wb") as fh:
                fh.write(b"OLD-DATA")
            os.utime(p, (0, 0))
        self.ctx = _Ctx(self.tmp, [self.inside], self.vault)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cleanup(self, *paths):
        return _do_cleanup(ActionRequest(action="disk.cleanup", params={"paths": list(paths)}),
                           self.ctx)

    def test_out_of_scope_root_is_refused_and_file_untouched(self):
        res = self._cleanup(self.outside)
        self.assertFalse(res.ok, f"out-of-scope root must not report success: {res.detail}")
        self.assertFalse(res.verified)
        self.assertIn("policy.cleanup_paths", res.detail)
        self.assertTrue(os.path.exists(os.path.join(self.outside, "old.log")),
                        "refused cleanup must not touch the file")

    def test_in_scope_cleanup_quarantines_and_rolls_back(self):
        res = self._cleanup(self.inside)
        self.assertTrue(res.ok, res.detail)
        self.assertTrue(res.verified, res.detail)
        self.assertFalse(os.path.exists(os.path.join(self.inside, "old.log")),
                         "in-scope cleanup must remove the live file")
        self.assertIsNotNone(res.rollback_point, "quarantine must yield a rollback point")
        restored = self.ctx.backup.restore(res.rollback_point)
        self.assertTrue(restored.get("ok"), f"rollback failed: {restored}")
        with open(os.path.join(self.inside, "old.log"), "rb") as fh:
            self.assertEqual(fh.read(), b"OLD-DATA", "rollback must be byte-exact")

    def test_mixed_roots_clean_permitted_and_report_rejected(self):
        res = self._cleanup(self.inside, self.outside)
        self.assertTrue(res.ok, res.detail)
        self.assertIn("rejected=", res.detail)
        self.assertIn("outside", res.detail)
        self.assertFalse(os.path.exists(os.path.join(self.inside, "old.log")))
        self.assertTrue(os.path.exists(os.path.join(self.outside, "old.log")))


if __name__ == "__main__":
    unittest.main()
