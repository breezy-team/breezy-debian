#    test_merge_upstream.py -- Testsuite for builddeb's upstream merging.
#    Copyright (C) 2007 James Westby <jw+debian@jameswestby.net>
#
#    This file is part of bzr-builddeb.
#
#    bzr-builddeb is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    bzr-builddeb is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with bzr-builddeb; if not, write to the Free Software
#    Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
#

import sys

from debian.changelog import Changelog, Version

from ....tests import (
    TestCaseWithTransport,
)

from ..merge_upstream import (
    changelog_add_new_version,
    get_upstream_branch_location,
    is_packaging_repository,
)


class _Config:
    upstream_branch = "https://example.com/foo.git"
    upstream_branch_browse = None


class GetUpstreamBranchLocationTests(TestCaseWithTransport):
    def _hide_module(self, name):
        try:
            old = sys.modules[name]
        except KeyError:
            self.addCleanup(sys.modules.pop, name, None)
        else:
            self.addCleanup(sys.modules.__setitem__, name, old)
        # None makes the import system raise ImportError for the name.
        sys.modules[name] = None

    def test_configured_without_lintian_brush(self):
        self._hide_module("lintian_brush")
        self._hide_module("lintian_brush.vcs")
        tree = self.make_branch_and_tree(".")
        self.assertEqual(
            ("https://example.com/foo.git", None),
            get_upstream_branch_location(tree, "", _Config()),
        )


class ChangelogAddNewVersionTests(TestCaseWithTransport):
    def test_add_new(self):
        tree = self.make_branch_and_tree(".")
        tree.lock_write()
        self.addCleanup(tree.unlock)
        tree.mkdir("debian")
        changelog_add_new_version(tree, "", "1.0", "sid", None, "somepkg")
        # changelog_add_new_version will version the changelog if it was
        # created
        with open("debian/changelog", "rb") as f:
            cl = Changelog(f)
        self.assertEqual(cl._blocks[0].package, "somepkg")
        self.assertEqual(cl._blocks[0].distributions, "UNRELEASED")
        self.assertEqual(cl._blocks[0].version, Version("1.0-1"))
        self.assertEqual([], list(tree.filter_unversioned_files(["debian/changelog"])))


class _Datum:
    def __init__(self, value):
        self.value = value


class _GuessingConfig:
    upstream_branch = None


class UpstreamBranchLocationTests(TestCaseWithTransport):
    def make_tree(self, vcs_git):
        tree = self.make_branch_and_tree(".")
        control = "Source: foo\n"
        if vcs_git is not None:
            control += f"Vcs-Git: {vcs_git}\n"
        self.build_tree_contents([("debian/",), ("debian/control", control)])
        tree.add(["debian", "debian/control"])
        return tree

    def guess(self, repository):
        import upstream_ontologist.guess

        self.overrideAttr(
            upstream_ontologist.guess,
            "guess_upstream_metadata",
            lambda *args, **kwargs: {"Repository": _Datum(repository)},
        )

    def test_is_packaging_repository(self):
        tree = self.make_tree("https://salsa.debian.org/debian/foo.git -b debian/sid")
        self.assertTrue(
            is_packaging_repository(tree, "", "https://salsa.debian.org/debian/foo.git")
        )
        self.assertTrue(
            is_packaging_repository(tree, "", "https://salsa.debian.org/debian/foo/")
        )
        self.assertTrue(
            is_packaging_repository(
                tree, "", "https://salsa.debian.org/debian/foo.git/.git"
            )
        )
        self.assertFalse(
            is_packaging_repository(tree, "", "https://github.com/example/foo")
        )

    def test_no_vcs_field(self):
        tree = self.make_tree(None)
        self.assertFalse(
            is_packaging_repository(tree, "", "https://salsa.debian.org/debian/foo.git")
        )

    def test_guessed_packaging_repository(self):
        tree = self.make_tree("https://salsa.debian.org/debian/foo.git")
        self.guess("https://salsa.debian.org/debian/foo.git")
        self.assertEqual(
            (None, None), get_upstream_branch_location(tree, "", _GuessingConfig())
        )

    def test_guessed_upstream_repository(self):
        tree = self.make_tree("https://salsa.debian.org/debian/foo.git")
        self.guess("https://github.com/example/foo")
        location, _browse = get_upstream_branch_location(tree, "", _GuessingConfig())
        self.assertEqual("https://github.com/example/foo", location)
