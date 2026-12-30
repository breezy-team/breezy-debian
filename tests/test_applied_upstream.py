#    test_applied_upstream.py -- Tests for finding patches applied upstream
#    Copyright (C) 2026 Jelmer Vernooĳ <jelmer@jelmer.uk>
#
#    This file is part of breezy-debian.
#
#    breezy-debian is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    breezy-debian is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with breezy-debian; if not, write to the Free Software
#    Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
#

from breezy.git.mapping import default_mapping

from ....tests import TestCase, TestCaseWithTransport
from ....tests.features import ExecutableFeature
from ..applied_upstream import (
    AppliedUpstream,
    merged_pull_request,
    origin_commits,
    pull_requests,
)
from ..quilt_refresh import QuiltPatchDoesNotApply, refresh_quilt_patches

quilt_feature = ExecutableFeature("quilt")

SHA = "4ffa53d642c377047b98e239f84f6d40ba5141d4"
DIFF = b"--- a/a\n+++ b/a\n@@ -1 +1 @@\n-old\n+new\n"
CHANGELOG = """\
blah (1.1-1) UNRELEASED; urgency=medium

  * New upstream release.

 -- Joe Example <joe@example.com>  Mon, 02 Sep 2019 00:23:11 +0000
"""


class OriginCommitsTests(TestCase):
    def assertCommits(self, expected, header):
        self.assertEqual(expected, origin_commits(header.encode() + b"\n" + DIFF))

    def test_urls(self):
        for origin in [
            f"upstream, https://github.com/a/b/commit/{SHA}",
            f"backport, https://github.com/a/b/commit/{SHA}.patch",
            f"https://gitlab.com/a/b/-/commit/{SHA}",
            f"https://github.com/a/b/pull/761/commits/{SHA}",
            f"upstream, https://git.example.org/b.git/commit/?id={SHA}",
            f"https://git.example.org/?p=b.git;a=commit;h={SHA}",
            f"commit:{SHA}",
            f"upstream,\n https://github.com/a/b/commit/{SHA}",
        ]:
            self.assertCommits([SHA], f"Origin: {origin}\n")

    def test_applied_upstream(self):
        self.assertCommits(
            ["b8890233"],
            "Applied-Upstream: 1.2, https://github.com/a/b/commit/b8890233\n",
        )

    def test_not_a_commit(self):
        self.assertCommits([], "Origin: https://github.com/a/b/pull/98\n")

    def test_other_field(self):
        self.assertCommits([], f"Description: Revert commit {SHA}\n")

    def test_in_diff(self):
        self.assertEqual([], origin_commits(DIFF + f"+\nOrigin: commit:{SHA}".encode()))


class PullRequestTests(TestCase):
    def assertPullRequests(self, expected, header, url="https://github.com/a/b"):
        patch = header.encode() + b"\n" + DIFF
        self.assertEqual(expected, pull_requests(patch, url))

    def test_forwarded(self):
        header = "Forwarded: https://github.com/a/b/pull/98\n"
        self.assertPullRequests([98], header)
        self.assertPullRequests([98], header, "git://github.com/A/b.git/")

    def test_origin(self):
        self.assertPullRequests(
            [98, 99],
            "Origin: upstream, https://github.com/a/b/pull/98.diff\n"
            "Applied-Upstream: https://github.com/a/b/pull/99/commits\n",
        )

    def test_gitlab(self):
        self.assertPullRequests(
            [5],
            "Forwarded: https://gitlab.com/a/c/b/-/merge_requests/5\n",
            "https://gitlab.com/a/c/b.git",
        )

    def test_other_repository(self):
        self.assertPullRequests([], "Forwarded: https://github.com/c/b/pull/98\n")
        self.assertPullRequests([], "Forwarded: https://example.com/a/b/pull/98\n")

    def test_other_field(self):
        self.assertPullRequests([], "Bug: https://github.com/a/b/pull/98\n")

    def test_merged(self):
        for message, expected in [
            ("Merge pull request #400 from a/fix\n\nFix it", 400),
            ("Merge pull request 'Fix it' (#4) from a/fix into main", 4),
            ("Fix it (#351)", 351),
            ("Fix it (#351)\n\n* Address review", 351),
            ("Fix #3 (#351)", 351),
            ("Merge branch 'fix' into 'main'\n\nSee merge request a/b!12\n", 12),
            ("Update changelog for #400 and #401", None),
            ("Fix it\n\nLike before (#351)", None),
        ]:
            self.assertEqual(expected, merged_pull_request(message), message)


class AppliedUpstreamTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.upstream = self.make_branch_and_tree("upstream", format="git")
        self.old = self.commit("old\n", "1.0")
        self.fix = self.commit("new\n", message="Fix it (#7)")
        self.new = self.commit("newer\n", "1.1")
        self.later = self.commit("newest\n", message="Fix it better (#8)")
        self.packaging = self.make_branch_and_tree("packaging", format="git")

    def commit(self, contents, version=None, message="Change"):
        self.build_tree_contents([("upstream/a", contents)])
        self.upstream.add(["a"])
        revid = self.upstream.commit(message)
        if version is not None:
            self.upstream.branch.tags.set_tag(f"v{version}", revid)
        return default_mapping.revision_id_bzr_to_foreign(revid)[0].decode()

    def checker(self, new_version="1.1"):
        return AppliedUpstream(
            self.packaging, self.upstream.branch, "blah", "1.0", new_version
        )

    def patch(self, *commits):
        return b"".join(f"Origin: commit:{c}\n".encode() for c in commits) + DIFF

    def test_new(self):
        self.assertTrue(self.checker()(self.patch(self.fix)))
        self.assertTrue(self.checker()(self.patch(self.fix[:8])))

    def test_not_released(self):
        self.assertFalse(self.checker()(self.patch(self.later)))
        self.assertFalse(self.checker()(self.patch(self.fix, self.later)))

    def test_in_old_version(self):
        self.assertFalse(self.checker()(self.patch(self.old)))

    def test_unknown_commit(self):
        self.assertFalse(self.checker()(self.patch(SHA)))
        self.assertFalse(self.checker()(self.patch(SHA[:8])))

    def test_pull_request(self):
        url = self.upstream.branch.user_url.partition(",")[0].rstrip("/")

        def forwarded(number):
            return f"Forwarded: {url}/pull/{number}\n".encode()

        self.assertTrue(self.checker()(forwarded(7) + DIFF))
        self.assertFalse(self.checker()(forwarded(8) + DIFF))
        # The commit of the branch can be different from what was merged.
        self.assertTrue(self.checker()(forwarded(7) + self.patch(SHA)))

    def test_no_commit(self):
        self.assertFalse(self.checker()(DIFF))

    def test_unknown_version(self):
        self.assertFalse(self.checker("1.2")(self.patch(self.fix)))

    def make_package(self, source):
        self.requireFeature(quilt_feature)
        self.overrideEnv("DEBFULLNAME", "Joe Example")
        self.overrideEnv("DEBEMAIL", "joe@example.com")
        self.build_tree_contents(
            [
                ("packaging/a", source),
                ("packaging/debian/",),
                ("packaging/debian/changelog", CHANGELOG),
                ("packaging/debian/patches/",),
                ("packaging/debian/patches/series", "fix.patch\n"),
                ("packaging/debian/patches/fix.patch", self.patch(self.fix)),
            ]
        )
        self.packaging.smart_add([self.packaging.basedir])
        self.packaging.commit("Initial.")

    def refresh(self, **kwargs):
        with self.packaging.lock_write():
            refresh_quilt_patches(
                self.packaging,
                self.packaging.basis_tree(),
                committer="Joe Example <joe@example.com>",
                **kwargs,
            )

    def test_drop(self):
        self.make_package("newer\n")
        self.assertRaises(QuiltPatchDoesNotApply, self.refresh)
        self.refresh(applied_upstream=self.checker())
        self.assertFalse(self.packaging.has_filename("debian/patches"))
        self.assertFileEqual(
            CHANGELOG.replace(
                "release.\n", "release.\n  * Drop patch fix.patch, applied upstream.\n"
            ),
            "packaging/debian/changelog",
        )

    def test_still_applies(self):
        self.make_package("old\n")
        self.refresh(applied_upstream=self.checker())
        self.assertFileEqual("fix.patch\n", "packaging/debian/patches/series")
