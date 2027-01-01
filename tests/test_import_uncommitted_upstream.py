# Copyright (C) 2027 Jelmer Vernooij <jelmer@jelmer.uk>
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

import glob
import os
import shutil
import tempfile

from debian.changelog import Version

from .. import import_uncommitted as _mod_import_uncommitted
from ..apt_repo import Apt
from ..import_uncommitted import (
    SnapshotMissing,
    TreeUpstreamVersionMissing,
    import_uncommitted,
)
from . import BuilddebTestCase, SourcePackageBuilder


class DirectoryApt(Apt):
    """Apt repository with a single source package, from a directory."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, exc_tp, exc_val, exc_tb):
        return False

    def retrieve_source(self, source_name, target_directory, source_version=None):
        for path in glob.glob(os.path.join(self.path, source_name + "_*")):
            shutil.copy(path, target_directory)


class ImportUncommittedTests(BuilddebTestCase):
    """Import into a Git repository that has no tag for the upstream version."""

    def setUp(self):
        super().setUp()
        # Breezy doesn't let tests open branches outside of their directory.
        self.overrideAttr(tempfile, "tempdir", self.test_dir)
        self.snapshots = {}

        def download_snapshot(package, version, output_dir):
            try:
                path = self.snapshots[version]
            except KeyError as e:
                raise SnapshotMissing(package, version) from e
            for name in os.listdir(path):
                shutil.copy(os.path.join(path, name), output_dir)
            return os.path.join(output_dir, "{}_{}.dsc".format(package, version))

        self.overrideAttr(
            _mod_import_uncommitted, "download_snapshot", download_snapshot
        )

    def build(self, builder, version):
        builder.build()
        path = os.path.abspath("archive-%s" % version)
        os.mkdir(path)
        for name in [builder.dsc_name(), builder.tar_name(), builder.diff_name()]:
            shutil.copy(name, path)
        self.snapshots[Version(version)] = path

    def make_package(self, version):
        builder = SourcePackageBuilder("package", Version(version))
        builder.add_upstream_file("README", "Hi\n")
        builder.add_default_control()
        self.build(builder, version)
        tree = self.make_branch_and_tree("packaging", format="git")
        builder._make_files(builder.upstream_files, "packaging")
        builder.write_debian_files("packaging")
        tree.smart_add(["packaging"])
        revid = tree.commit("Release", committer="Joe <joe@example.com>")
        tree.branch.tags.set_tag("debian/%s" % version, revid)
        return builder, tree

    def run_import(self, tree, old_version, new_version):
        return import_uncommitted(
            tree,
            "",
            DirectoryApt(self.snapshots[Version(new_version)]),
            "package",
            tree_version=Version(old_version),
        )

    def test_same_upstream(self):
        old, new = "0.34.1+really0.25.0-2", "0.34.1+really0.25.0-3"
        builder, tree = self.make_package(old)
        old_revid = tree.last_revision()
        builder.new_version(Version(new))
        builder.add_debian_file("debian/rules", "new\n")
        self.build(builder, new)

        ret = self.run_import(tree, old, new)

        revid = tree.last_revision()
        self.assertEqual([(new, Version(new), revid)], ret)
        self.assertEqual(
            [old_revid], tree.branch.repository.get_revision(revid).parent_ids
        )
        self.assertFileEqual("new\n", "packaging/debian/rules")
        upstream_revid = tree.branch.tags.lookup_tag("upstream/0.34.1+really0.25.0")
        upstream_tree = tree.branch.repository.revision_tree(upstream_revid)
        self.assertEqual(
            ["", "README"], [e[0] for e in upstream_tree.iter_entries_by_dir()]
        )

    def test_new_upstream(self):
        old, new = "1.0-1", "1.1-1"
        builder, tree = self.make_package(old)
        old_revid = tree.last_revision()
        builder.new_version(Version(new))
        builder.add_upstream_file("NEWS", "New\n")
        self.build(builder, new)

        ret = self.run_import(tree, old, new)

        revid = tree.last_revision()
        self.assertEqual([(new, Version(new), revid)], ret)
        tags = tree.branch.tags
        self.assertEqual(
            [old_revid, tags.lookup_tag("upstream/1.1")],
            tree.branch.repository.get_revision(revid).parent_ids,
        )
        self.assertFileEqual("New\n", "packaging/NEWS")

    def test_not_in_snapshot(self):
        old, new = "1.0-1", "1.0-2"
        builder, tree = self.make_package(old)
        builder.new_version(Version(new))
        self.build(builder, new)
        del self.snapshots[Version(old)]

        e = self.assertRaises(
            TreeUpstreamVersionMissing, self.run_import, tree, old, new
        )
        self.assertEqual("unable to find upstream version '1.0'", str(e))
