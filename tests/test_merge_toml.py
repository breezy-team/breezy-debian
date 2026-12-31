#    test_merge_toml.py -- Porting patches to a new version of the source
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

"""Tests for merging TOML files by structure."""

import tomllib

from ....merge import Merger
from ....tests import TestCase, TestCaseWithTransport
from ..merge_toml import TomlConflict, TomlFileMerger, merge_toml

BASE = b"""\
# A comment
name = "foo"
list = ["a", "b"]

[[bench]]
name = "one"
harness = false

[group.first]
version = "1"
"""
BENCH = b'[[bench]]\nname = "one"\nharness = false\n\n'
GROUP = b'\n[group.first]\nversion = "1"\n'


class MergeTomlTests(TestCase):
    def assertMerged(self, expected, this, other, base=BASE):
        self.assertEqual(expected.decode(), merge_toml(base, this, other).decode())

    def assertConflict(self, reason, this, other, base=BASE):
        e = self.assertRaises(TomlConflict, merge_toml, base, this, other)
        self.assertEqual(reason, str(e))

    def test_remove_changed_table(self):
        without = BASE.replace(GROUP, b"")
        # The empty line belongs to the previous table.
        self.assertMerged(without + b"\n", BASE.replace(b'"1"', b'"2"'), without)

    def test_remove_from_group(self):
        added = b'\n[group.second]\nversion = "1"\n'
        self.assertMerged(
            BASE.replace(GROUP, b"") + added,
            BASE + added,
            BASE.replace(GROUP, b""),
        )

    def test_removed_from_group_here(self):
        added = b'\n[group.second]\nversion = "1"\n'
        self.assertConflict(
            "group: removed, but added to", BASE.replace(GROUP, b""), BASE + added
        )

    def test_remove_from_array_of_tables(self):
        added = b'[[bench]]\nname = "two"\n\n'
        self.assertMerged(
            BASE.replace(BENCH, added),
            BASE.replace(BENCH, BENCH + added),
            BASE.replace(BENCH, b""),
        )

    def test_remove_extended_table(self):
        self.assertConflict(
            "group.first: removed, but added to",
            BASE + b'other = "x"\n',
            BASE.replace(GROUP, b""),
        )

    def test_remove_empty_array(self):
        self.assertMerged(b"", b'a = ["x"]\n', b"", base=b"a = []\n")

    def test_both_change_array(self):
        self.assertMerged(
            BASE.replace(b'["a", "b"]', b'["b", "c"]'),
            BASE.replace(b'["a", "b"]', b'["a", "b", "c"]'),
            BASE.replace(b'["a", "b"]', b'["b"]'),
        )

    def test_remove_changed_element(self):
        self.assertConflict(
            "list: both removed or changed elements",
            BASE.replace(b'"b"', b'"b2"'),
            BASE.replace(b'"a", "b"', b'"a"'),
        )

    def test_same_key(self):
        self.assertConflict(
            "name: changed from 'foo' to 'bar' and 'blah'",
            BASE.replace(b"foo", b"bar"),
            BASE.replace(b"foo", b"blah"),
        )

    def test_both_added(self):
        self.assertConflict("new: both added", b"new = 1\n" + BASE, b"new = 2\n" + BASE)

    def test_both_added_table(self):
        small = BASE + b"\n[new]\na = 1\n"
        large = BASE + b"\n[new]\nb = 1\na = 1\n"
        self.assertMerged(large, large, small)
        self.assertConflict(
            "new: both added",
            BASE + b"\n[new]\na = 1\nc = 1\n",
            large,
        )

    def test_invalid(self):
        self.assertRaises(tomllib.TOMLDecodeError, merge_toml, BASE, BASE, b"[[")


class MergeTomlFileTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        Merger.hooks.install_named_hook("merge_file_content", TomlFileMerger, "TOML")

    def merge(self, base, this, other):
        tree = self.make_branch_and_tree("this")
        self.build_tree_contents([("this/debcargo.toml", base)])
        tree.add(["debcargo.toml"])
        tree.commit("Base")
        other_tree = tree.controldir.sprout("other").open_workingtree()
        self.build_tree_contents(
            [("this/debcargo.toml", this), ("other/debcargo.toml", other)]
        )
        tree.commit("This")
        other_tree.commit("Other")
        return tree.merge_from_branch(other_tree.branch)

    def test_merge(self):
        self.assertEqual(
            [], self.merge(b"a = 1\nb = 1\n", b"a = 2\nb = 1\n", b"a = 1\n")
        )
        self.assertFileEqual(b"a = 2\n", "this/debcargo.toml")

    def test_moved_table(self):
        # difflib can match the lines of these without a conflict, but the
        # algorithm that Breezy uses can not.
        profile = b"[profile]\nlevel = 3\n\n"
        foo = b'[foo]\nversion = "1"\noptional = true\n\n'
        bar = b'[bar]\nversion = "1"\noptional = true\n\n'
        new_foo = foo.replace(b'"1"', b'"2"')
        self.assertEqual(
            [],
            self.merge(
                profile + foo + bar,
                foo + profile + bar + b"[features]\n",
                profile + new_foo + bar,
            ),
        )
        self.assertFileEqual(
            new_foo + profile + bar + b"[features]\n", "this/debcargo.toml"
        )

    def test_conflict(self):
        self.assertEqual(1, len(self.merge(b"a = 1\n", b"a = 2\n", b"a = 3\n")))
        self.assertFileEqual(
            b"<<<<<<< TREE\na = 2\n=======\na = 3\n>>>>>>> MERGE-SOURCE\n",
            "this/debcargo.toml",
        )

    def test_invalid(self):
        self.assertEqual(1, len(self.merge(b"a = 1\n", b"a =\n", b"a = 3\n")))
