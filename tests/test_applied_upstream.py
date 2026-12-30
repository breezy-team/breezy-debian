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
from ..applied_upstream import AppliedUpstream, origin_commits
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


class AppliedUpstreamTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.upstream = self.make_branch_and_tree("upstream", format="git")
        self.old = self.commit("old\n", "1.0")
        self.fix = self.commit("new\n")
        self.new = self.commit("newer\n", "1.1")
        self.later = self.commit("newest\n")
        self.packaging = self.make_branch_and_tree("packaging", format="git")

    def commit(self, contents, version=None):
        self.build_tree_contents([("upstream/a", contents)])
        self.upstream.add(["a"])
        revid = self.upstream.commit(contents)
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
