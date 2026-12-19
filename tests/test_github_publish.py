"""GitHub publisher tests with a fake transport (no network).

Contract: append-only releases, docs-bundle-only assets, tag must already exist
and its tree must be clean, and a real publish is verified by pulling the asset
back and comparing per-file hashes.
"""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from autonomic import github_publish as gp  # noqa: E402


def make_docs_zip(path, version="1.0.1", extra=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("README.md", "# AutonomicOps\n")
        z.writestr("docs/QUICKSTART.md", "quick start\n")
        z.writestr(f"release/docs/{version}.md", f"# {version}\n")
        z.writestr("LICENSE", "MIT\n")
        for name, body in extra:
            z.writestr(name, body)
    return path


class FakeTransport:
    def __init__(self, existing_tags=(), tag_refs=None, tag_paths=None, asset_conflict=False):
        self.calls = []
        self.existing_tags = set(existing_tags)
        self.tag_refs = {"v1.0.1": ("sha-c1", "commit")} if tag_refs is None else tag_refs
        self.tag_paths = (["README.md", "src/autonomic/executor.py"] if tag_paths is None
                          else tag_paths)
        self.asset_conflict = asset_conflict
        self.released = {}
        self.stored = {}

    def request(self, method, url, headers, data=None):
        self.calls.append((method, url, data))
        if method == "DELETE":
            raise AssertionError("publisher must never issue DELETE")
        if "/releases/tags/" in url and method == "GET":
            tag = url.rsplit("/", 1)[-1]
            if tag in self.released:
                return 200, json.dumps(self.released[tag]).encode()
            if tag in self.existing_tags:
                return 200, json.dumps({"id": 1, "tag_name": tag,
                                        "html_url": "https://github.com/o/r/releases/tag/" + tag,
                                        "assets": []}).encode()
            return 404, b'{"message":"Not Found"}'
        if "/git/ref/tags/" in url and method == "GET":
            tag = url.rsplit("/", 1)[-1]
            if tag in self.tag_refs:
                sha, typ = self.tag_refs[tag]
                return 200, json.dumps({"ref": f"refs/tags/{tag}",
                                        "object": {"sha": sha, "type": typ}}).encode()
            return 404, b'{"message":"Not Found"}'
        if "/git/tags/" in url and method == "GET":
            return 200, json.dumps({"object": {"sha": "sha-c1", "type": "commit"}}).encode()
        if "/git/trees/" in url and method == "GET":
            return 200, json.dumps({"tree": [{"path": p, "type": "blob"} for p in self.tag_paths],
                                    "truncated": False}).encode()
        if url.endswith("/releases") and method == "POST":
            body = json.loads(data.decode())
            rel = {"id": 42, "tag_name": body["tag_name"],
                   "html_url": "https://github.com/o/r/releases/" + body["tag_name"],
                   "assets": [],
                   "upload_url": "https://uploads.github.com/repos/o/r/releases/42/assets{?name,label}"}
            self.released[body["tag_name"]] = rel
            return 201, json.dumps(rel).encode()
        if "/assets" in url and method == "POST":
            if self.asset_conflict:
                return 422, b'{"message":"Validation Failed"}'
            name = url.split("name=", 1)[-1]
            self.stored[name] = data
            asset = {"id": 7, "name": name, "size": len(data or b""), "state": "uploaded",
                     "url": "https://api.github.com/repos/o/r/releases/assets/7"}
            rel = next(iter(self.released.values()))
            rel["assets"] = [asset]
            return 201, json.dumps(asset).encode()
        if url.endswith("/releases/assets/7") and method == "GET":
            return 200, self.stored[next(iter(self.stored))]
        return 200, b"{}"


class TestGitHubPublisher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ao_gh_")
        self.asset = make_docs_zip(os.path.join(self.tmp, "AutonomicOps-1.0.1-docs.zip"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dry_run_makes_no_mutation(self):
        t = FakeTransport()
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=True)
        self.assertTrue(r["ok"] and r["dry_run"], r)
        self.assertTrue(all(m == "GET" for m, _u, _d in t.calls), t.calls)

    def test_existing_release_refused_no_overwrite(self):
        t = FakeTransport(existing_tags={"v1.0.1"})
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=False)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "release_exists_no_overwrite")
        self.assertFalse(any(m == "POST" for m, _u, _d in t.calls))

    def test_new_release_creates_uploads_and_verifies(self):
        t = FakeTransport()
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=False)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["uploaded"], ["AutonomicOps-1.0.1-docs.zip"])
        self.assertTrue(r["verify"]["ok"], r["verify"])
        methods = [m for m, _u, _d in t.calls]
        self.assertIn("POST", methods)
        self.assertNotIn("DELETE", methods)

    def test_asset_conflict_refused_not_deleted(self):
        t = FakeTransport(asset_conflict=True)
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=False)
        self.assertFalse(r["ok"])
        self.assertEqual(r["failed"][0]["reason"], "asset_exists_no_overwrite")
        self.assertNotIn("DELETE", [m for m, _u, _d in t.calls])

    def test_missing_token_refused_on_real_publish(self):
        p = gp.GitHubPublisher("o", "r", token="", transport=FakeTransport())
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=False)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "missing_token")

    def test_missing_tag_refused(self):
        p = gp.GitHubPublisher("o", "r", token="x", transport=FakeTransport(tag_refs={}))
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "tag_missing")

    def test_tag_with_internal_files_refused(self):
        t = FakeTransport(tag_paths=["README.md", "release/receipts/1.0.1.json"])
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "tag_tree_has_internal_files")

    def test_portable_asset_content_rejected(self):
        bad = make_docs_zip(os.path.join(self.tmp, "AutonomicOps-1.0.1-docs.zip"),
                            extra=[("AO-Studio-portable-1.0.1.exe", "MZ")])
        p = gp.GitHubPublisher("o", "r", token="x", transport=FakeTransport())
        r = p.publish("1.0.1", "notes", [bad], dry_run=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "asset_content_rejected")

    def test_verify_detects_content_drift(self):
        t = FakeTransport()
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        p.publish("1.0.1", "notes", [self.asset], dry_run=False)
        # tamper with what GitHub would serve back
        t.stored["AutonomicOps-1.0.1-docs.zip"] = b"not the same zip"
        v = p.verify_published("1.0.1", self.asset)
        self.assertFalse(v["ok"])

    def test_commit_docs_dry_run_no_push(self):
        p = gp.GitHubPublisher("o", "r", token="x", transport=FakeTransport())
        r = p.commit_and_push_docs(self.tmp, ["README.md"], "docs", allow_push=False)
        self.assertTrue(r["ok"] and r["pushed"] is False)

    def test_load_token_from_file(self):
        os.makedirs(os.path.join(self.tmp, ".secrets"))
        with open(os.path.join(self.tmp, ".secrets", "github_token"), "w") as fh:
            fh.write("tok123\n")
        old = {k: os.environ.pop(k, None) for k in ("GITHUB_TOKEN", "GH_TOKEN")}
        try:
            self.assertEqual(gp.load_token(self.tmp), "tok123")
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()


class TestDocsConsistency(unittest.TestCase):
    """The bundle must carry the CURRENT release doc (docs_stale_bundle)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ao_docs_")
        self.asset = make_docs_zip(os.path.join(self.tmp, "AutonomicOps-1.0.1-docs.zip"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _doc_sha(self):
        import hashlib
        with zipfile.ZipFile(self.asset) as z:
            return hashlib.sha256(z.read("release/docs/1.0.1.md")).hexdigest()

    def test_stale_bundle_refused(self):
        t = FakeTransport()
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=True,
                      expected_docs_sha256="0" * 64)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "docs_stale_bundle")
        self.assertFalse(any(m == "POST" for m, _u, _d in t.calls))

    def test_matching_doc_passes(self):
        t = FakeTransport()
        p = gp.GitHubPublisher("o", "r", token="x", transport=t)
        r = p.publish("1.0.1", "notes", [self.asset], dry_run=True,
                      expected_docs_sha256=self._doc_sha())
        self.assertTrue(r["ok"], r)
        self.assertEqual(r.get("docs_sha256"), self._doc_sha())


class TestAllowlistGuard(unittest.TestCase):
    """Internal tooling such as studio/ must be refused in a docs asset."""

    def test_studio_in_bundle_is_refused(self):
        import tempfile, os
        d = tempfile.mkdtemp(prefix="ao_inc_")
        try:
            p = make_docs_zip(os.path.join(d, "AutonomicOps-1.0.1-docs.zip"),
                              extra=[("studio/app.py", "print(1)\n")])
            r = gp.inspect_docs_zip(p, "1.0.1")
            self.assertFalse(r["ok"])
            self.assertTrue(any("studio/app.py" in x for x in r["problems"]), r["problems"])
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_unknown_file_is_refused(self):
        import tempfile, os
        d = tempfile.mkdtemp(prefix="ao_inc2_")
        try:
            p = make_docs_zip(os.path.join(d, "AutonomicOps-1.0.1-docs.zip"),
                              extra=[("notes/secret.txt", "x")])
            r = gp.inspect_docs_zip(p, "1.0.1")
            self.assertFalse(r["ok"])
            self.assertTrue(any("not allowed" in x for x in r["problems"]), r["problems"])
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)
