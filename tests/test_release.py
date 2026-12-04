import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", root / "origin.git"], check=True)
        project = root / "project"
        subprocess.run(["git", "clone", "--quiet", str(root / "origin.git"), str(project)], check=True,
                       stderr=subprocess.DEVNULL)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(project)
        release.git("config", "user.email", "developer@example.test")
        release.git("config", "user.name", "Developer")
        self.base = self.commit("chore: initialize")
        self.releases = {}
        self.posts = []
        self.fail_post = False
        self.fail_get = False
        self.api = release.Releases("https://api.example.test/repos/owner/project", "test-token")
        self.enterContext(patch.object(self.api, "request", side_effect=self.api_request))

    def api_request(self, path, payload=None):
        if payload is None:
            if self.fail_get:
                raise HTTPError(path, 503, "Unavailable", {}, None)
            tag = path.removeprefix("/releases/tags/")
            if tag not in self.releases:
                raise HTTPError(path, 404, "Not Found", {}, None)
            return self.releases[tag]
        self.assertEqual(path, "/releases")
        if self.fail_post:
            raise HTTPError(path, 503, "Unavailable", {}, None)
        tag = payload["tag_name"]
        # The real tag must already exist in the bare remote at the tested SHA.
        remote_sha = release.git("--git-dir=../origin.git", "rev-parse", f"{tag}^{{commit}}").strip()
        self.assertEqual(remote_sha, payload["target_commitish"])
        self.assertTrue(payload["generate_release_notes"])
        self.posts.append(payload)
        self.releases[tag] = dict(payload)
        return payload

    def commit(self, subject, body=None, branch="main"):
        args = ["commit", "--allow-empty", "--quiet", "-m", subject]
        if body:
            args.extend(["-m", body])
        release.git(*args)
        release.git("push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
        return release.git("rev-parse", "HEAD").strip()

    def publish(self, sha=None):
        if sha:
            release.git("checkout", "--detach", "--quiet", sha)
        return release.run(release.git("rev-parse", "HEAD").strip(), "main", self.api)

    def test_docs_and_ci_only(self):
        for kind in ("docs", "test", "ci", "chore", "style", "build"):
            self.commit(f"{kind}: housekeeping")
        self.assertEqual(self.publish(), "No releasable commits.")
        self.assertFalse(self.posts)

    def test_initial_patch_and_scoped_feature(self):
        self.commit("fix(api): recover timeout")
        self.assertEqual(self.publish(), "Published v0.0.1.")
        self.commit("feat(ui): add export")
        self.assertEqual(self.publish(), "Published v0.1.0.")

    def test_newest_releasable_commit_need_not_be_last(self):
        self.commit("fix: repair parser")
        self.commit("feat: introduce parser")
        self.commit("docs: update examples")
        self.assertEqual(self.publish(), "Published v0.1.0.")

    def test_breaking_policy_and_manual_one_point_zero(self):
        self.commit("feat(api)!: replace endpoint")
        self.assertEqual(self.publish(), "Published v0.1.0.")
        self.commit("chore: stable API")
        release.git("tag", "v1.0.0")
        release.git("push", "--quiet", "origin", "v1.0.0")
        self.assertIn("manually managed", self.publish())
        self.commit("refactor: rename", "Details.\n\nBREAKING CHANGE: update client calls.")
        self.assertEqual(self.publish(), "Published v2.0.0.")
        self.commit("fix: update", "BREAKING-CHANGE: remove the old wire format.")
        self.assertEqual(self.publish(), "Published v3.0.0.")

    def test_all_patch_types(self):
        for index, kind in enumerate(("perf", "refactor", "revert", "fix"), start=1):
            with self.subTest(kind=kind):
                self.commit(f"{kind}(core): change")
                self.assertEqual(self.publish(), f"Published v0.0.{index}.")

    def test_strict_stable_tags_and_numerical_order(self):
        for tag in ("v2.9.9", "v2.10.0", "v8.0.0-rc.2", "v09.0.0", "v2", "nightly"):
            release.git("tag", tag)
        self.commit("fix: retain compatibility")
        self.assertEqual(self.publish(), "Published v2.10.1.")

    def test_successful_rerun_is_idempotent(self):
        self.commit("feat: ship")
        self.publish()
        self.assertIn("already published", self.publish())
        self.assertEqual(len(self.posts), 1)

    def test_interrupted_publication_recovers_after_newer_release(self):
        older = self.commit("feat: add feature")
        self.fail_post = True
        with self.assertRaises(HTTPError):
            self.publish()
        self.fail_post = False
        self.commit("fix: follow up")
        self.assertEqual(self.publish(), "Published v0.1.1.")
        self.assertEqual(self.publish(older), "Published v0.1.0.")
        self.assertEqual(self.posts[-1]["make_latest"], "false")

    def test_published_lookup_failure_does_not_attempt_creation(self):
        self.commit("fix: ship")
        self.fail_get = True
        with self.assertRaises(HTTPError):
            self.publish()
        self.assertFalse(self.posts)
        self.fail_get = False
        self.assertEqual(self.publish(), "Published v0.0.1.")

    def test_draft_is_preserved(self):
        self.commit("fix: ship")
        self.releases["v0.0.1"] = {"draft": True}
        with self.assertRaisesRegex(ValueError, "draft"):
            self.publish()
        self.assertFalse(self.posts)

    def test_delayed_older_run(self):
        older = self.commit("feat: first")
        self.commit("feat: second")
        self.publish()
        self.assertIn("superseded", self.publish(older))
        self.assertEqual(len(self.posts), 1)

    def test_unrelated_branch_and_global_tag_collision(self):
        release.git("switch", "--quiet", "-c", "experiment")
        other = self.commit("feat: experiment", branch="experiment")
        release.git("tag", "v0.1.0")
        release.git("push", "--quiet", "origin", "v0.1.0")
        self.assertIn("no longer on the default branch", self.publish())
        release.git("switch", "--quiet", "main")
        self.commit("feat: production")
        with self.assertRaisesRegex(ValueError, "already exists outside"):
            self.publish()
        self.assertEqual(release.git("--git-dir=../origin.git", "rev-parse", "v0.1.0").strip(), other)
        self.assertFalse(self.posts)

    def test_wrong_checkout(self):
        self.commit("fix: code")
        with self.assertRaisesRegex(ValueError, "tested commit"):
            release.run(self.base, "main", self.api)
        self.assertFalse(self.posts)

    def test_real_request_payload(self):
        with patch("scripts.release.urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'
            result = release.Releases("https://api.example.test", "abc").request("/releases", {"name": "v1"})
            request = send.call_args.args[0]
            self.assertEqual(result, {"ok": True})
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Authorization"), "Bearer abc")
            self.assertEqual(json.loads(request.data), {"name": "v1"})
