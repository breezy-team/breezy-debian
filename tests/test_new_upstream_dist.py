#    test_new_upstream_dist.py -- Tests for deb-new-upstream --dist-command
#    Copyright (C) 2026 Jelmer Vernooĳ <jelmer@debian.org>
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

"""Tests for deb-new-upstream --dist-command."""

import os
import tempfile

from . import BuilddebTestCase
from .. import new_upstream


class DistCommandTests(BuilddebTestCase):
    def test_repository_available(self):
        upstream = self.make_branch_and_tree("upstream", format="git")
        self.build_tree(["upstream/README", "upstream/.gitignore"])
        upstream.add(["README", ".gitignore"])
        upstream.branch.tags.set_tag("1.0", upstream.commit("Release 1.0"))
        tree = upstream.controldir.sprout("foo").open_workingtree()
        self.build_tree_contents(
            [
                ("foo/debian/",),
                ("foo/debian/control", b"Source: foo\n\nPackage: foo\n"),
                (
                    "foo/debian/changelog",
                    b"foo (1.0-1) unstable; urgency=medium\n\n  * Release.\n\n"
                    b" -- Joe Example <joe@example.com>  "
                    b"Mon, 01 Jan 2024 00:00:00 +0000\n",
                ),
            ]
        )
        tree.smart_add([tree.basedir])
        tree.commit("Release 1.0-1")
        self.build_tree_contents([("upstream/README", b"1.1\n")])
        upstream.branch.tags.set_tag("1.1", upstream.commit("Release 1.1"))
        # This accesses the network
        self.overrideAttr(
            new_upstream,
            "get_upstream_branch_location",
            lambda *args, **kwargs: (upstream.branch.user_url, None),
        )
        # Other directories can't be opened as branches in tests
        self.overrideAttr(tempfile, "tempdir", self.test_dir)

        os.chdir("foo")
        seen = os.path.join(self.test_dir, "seen")
        new_upstream.main([f"--dist-command=ls -A > {seen}; exit 2"])
        with open(seen) as f:
            self.assertEqual({".git", ".gitignore", "README"}, set(f.read().split()))
