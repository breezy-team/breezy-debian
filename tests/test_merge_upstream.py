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

from debian.changelog import Changelog, Version

from ....tests import (
    TestCaseWithTransport,
)

from ..merge_upstream import (
    changelog_add_new_version,
    do_import,
)
from . import make_new_upstream_tarball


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


class DoImportTests(TestCaseWithTransport):
    def test_import_new_upstream(self):
        tree = self.make_branch_and_tree("work")
        self.build_tree_contents([("work/README", "Hi\n")])
        tree.add(["README"])
        old_revid = tree.commit("Import upstream version 0.1")
        tree.branch.tags.set_tag("upstream-0.1", old_revid)
        self.build_tree_contents([("package-0.2/",), ("package-0.2/README", "Bye\n")])
        make_new_upstream_tarball("package-0.2", "package_0.2.orig.tar.gz")
        with tree.lock_write():
            [(_, tag, revid, _, _)] = do_import(
                tree,
                "",
                ["package_0.2.orig.tar.gz"],
                "package",
                "0.2",
                "0.1",
                None,
                None,
            )
        self.assertEqual("upstream-0.2", tag)
        self.assertEqual(revid, tree.branch.tags.lookup_tag("upstream-0.2"))
        rev = tree.branch.repository.get_revision(revid)
        self.assertEqual([old_revid], list(rev.parent_ids))
