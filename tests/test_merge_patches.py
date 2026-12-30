#    test_merge_patches.py -- Tests for merging quilt patches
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

"""Tests for merging quilt patches."""

import os

from ....merge import Merger, PerFileMerger
from ....tests import TestCase, TestCaseWithTransport
from ....tests.features import ExecutableFeature
from .. import quilt_patch_merge_hook_factory
from ..merge_patches import FileDiff, ParsedPatch, PatchMergeConflict, parse_patch

patch_feature = ExecutableFeature("patch")

SOURCE = "".join(f"{i}\n" for i in range(1, 21))
HEADER = "Description: Fix it\nForwarded: no\n\n"


def diff(old, new, start, before, after, path="a"):
    """Create a diff that replaces a line, with a line of context on both sides."""
    return (
        f"--- a/{path}\n+++ b/{path}\n@@ -{start},3 +{start},3 @@\n"
        f" {before}\n-{old}\n+{new}\n {after}\n"
    )


class ParsePatchTests(TestCase):
    def test_parts(self):
        first = b"diff --git a/a b/a\nindex 123..456 100644\n--- a/a\n+++ b/a\n"
        # The removed line looks like the start of another file.
        hunks = b"@@ -1,2 +1 @@\n--- a/b\n-+++ b/b\n+x\n@@ -9 +8 @@\n-y\n+z\n"
        second = b"--- /dev/null\n+++ b/d/b\t2020-01-01\n"
        added = b"@@ -0,0 +1 @@\n+x\n\\ No newline at end of file\n"
        self.assertEqual(
            ParsedPatch(
                HEADER.encode(),
                {"a": FileDiff(first, hunks), "d/b": FileDiff(second, added)},
                b"-- \n2.30\n",
            ),
            parse_patch(
                HEADER.encode() + first + hunks + second + added + b"-- \n2.30\n"
            ),
        )

    def assertUnsupported(self, reason, patch):
        e = self.assertRaises(PatchMergeConflict, parse_patch, patch.encode())
        self.assertEqual(reason, str(e))

    def test_unsupported(self):
        hunk = "@@ -1 +1 @@\n-a\n+b\n"
        self.assertUnsupported("no changes to files", "foo\n")
        self.assertUnsupported(
            "unsupported file name: b/../a", f"--- a/../a\n+++ b/../a\n{hunk}"
        )
        self.assertUnsupported(
            "changes a more than once", f"--- a/a\n+++ b/a\n{hunk}" * 2
        )
        self.assertUnsupported("incomplete hunk", "--- a/a\n+++ b/a\n@@ -1 +1 @@\n-a\n")
        self.assertUnsupported(
            "changes more than the contents of text files",
            f"rename from a\nrename to b\n--- a/a\n+++ b/b\n{hunk}",
        )


class QuiltPatchMergerTests(TestCaseWithTransport):
    _test_needs_features = [patch_feature]

    def setUp(self):
        super().setUp()
        # The test framework clears the hooks.
        self.install_hook(quilt_patch_merge_hook_factory)

    def install_hook(self, factory):
        Merger.hooks.install_named_hook("merge_file_content", factory, None)

    def merge(self, base, this, other):
        """Merge packages that are given as files by path.

        Returns: the merged fix.patch, and the conflicts
        """
        defaults = {"a": SOURCE, "debian/patches/series": "fix.patch\n"}
        tree = self.make_branch_and_tree("this", format="git")
        self.write(tree, {**defaults, **base})
        other_tree = tree.controldir.sprout("other").open_workingtree()
        self.write(tree, this)
        self.write(other_tree, other)
        tree.merge_from_branch(other_tree.branch)
        return (
            tree.get_file_text("debian/patches/fix.patch").decode(),
            [(c.typestring, c.path) for c in tree.conflicts()],
        )

    def write(self, tree, files):
        for path, contents in files.items():
            full_path = os.path.join(tree.basedir, path)
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "w") as f:
                f.write(contents)
        tree.smart_add([tree.basedir])
        tree.commit("change")

    def merge_patches(self, base, this, other, /, **kwargs):
        name = "debian/patches/fix.patch"
        sides = [{name: patch} for patch in (base, this, other)]
        for side, files in kwargs.items():
            sides[["base", "this", "other"].index(side)].update(files)
        return self.merge(*sides)

    def assertConflict(self, *args, **kwargs):
        _, conflicts = self.merge_patches(*args, **kwargs)
        self.assertEqual([("text conflict", "debian/patches/fix.patch")], conflicts)

    def test_changed_differently(self):
        # The count in the header of the hunk conflicts by line.
        base = HEADER + diff("5", "five", 4, "4", "6")
        this = HEADER + (
            "--- a/a\n+++ b/a\n@@ -2,5 +2,5 @@\n 2\n-3\n+three\n 4\n-5\n+five\n 6\n"
        )
        other = HEADER + (
            "--- a/a\n+++ b/a\n@@ -4,5 +4,5 @@\n 4\n-5\n+five\n 6\n-7\n+seven\n 8\n"
        )
        self.assertEqual(
            (
                HEADER + "--- a/a\n+++ b/a\n@@ -1,10 +1,10 @@\n 1\n 2\n-3\n+three\n 4\n"
                "-5\n+five\n 6\n-7\n+seven\n 8\n 9\n 10\n",
                [],
            ),
            self.merge_patches(base, this, other),
        )

    def test_new_upstream_version(self):
        # The source changed in one branch, and the patch in the other.
        source = "0\n0\n" + SOURCE
        self.assertEqual(
            (
                "Description: Fix it\nForwarded: yes\n\n--- a/a\n+++ b/a\n"
                "@@ -4,7 +4,7 @@\n 2\n 3\n 4\n-5\n+FIVE\n 6\n 7\n 8\n",
                [],
            ),
            self.merge_patches(
                HEADER + diff("5", "five", 4, "4", "6"),
                HEADER + diff("5", "five", 6, "4", "6"),
                HEADER.replace("no", "yes") + diff("5", "FIVE", 4, "4", "6"),
                this={"a": source},
            ),
        )

    def test_different_files(self):
        base = diff("5", "five", 4, "4", "6")
        # Sections that only one side changed are kept as they are.
        git = "diff --git a/b b/b\nindex 123..456 100644\n"
        this = base + git + diff("5", "five", 4, "4", "6", "b") + "-- \n2.30\n"
        other = base + diff("7", "seven", 6, "6", "8", "c") + "-- \n2.30\n"
        self.assertEqual(
            (
                base
                + git
                + diff("5", "five", 4, "4", "6", "b")
                + diff("7", "seven", 6, "6", "8", "c")
                + "-- \n2.30\n",
                [],
            ),
            self.merge_patches(
                base + "-- \n2.30\n", this, other, base={"b": SOURCE, "c": SOURCE}
            ),
        )

    def test_previous_patches(self):
        base = diff("five", "V", 4, "4", "6")
        self.assertEqual(
            (HEADER + diff("five", "5!", 4, "4", "6"), []),
            self.merge_patches(
                base,
                HEADER + diff("five", "V", 4, "4", "6"),
                diff("five", "5!", 4, "4", "6"),
                base={
                    "debian/patches/series": "first.patch\nfix.patch\n",
                    "debian/patches/first.patch": diff("5", "five", 4, "4", "6"),
                },
            ),
        )

    def test_added_file(self):
        def added(*lines):
            return f"--- /dev/null\n+++ b/n\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(
                f"+{line}\n" for line in lines
            )

        self.assertEqual(
            (added("0", "a", "b", "c", "d"), []),
            self.merge_patches(
                added("a", "b", "c"),
                added("0", "a", "b", "c"),
                added("a", "b", "c", "d"),
            ),
        )

    def test_header_conflict(self):
        change = diff("5", "five", 4, "4", "6")
        self.assertConflict("A: 1\n" + change, "A: 2\n" + change, "A: 3\n" + change)

    def test_source_conflict(self):
        self.assertConflict(
            *[diff("5", new, 4, "4", "6") for new in ("five", "V", "FIVE")]
        )

    def test_without_source(self):
        self.assertConflict(
            *[diff("5", new, 4, "4", "6", "gone") for new in ("five", "V", "FIVE")]
        )

    def test_uses_other_mergers(self):
        class JoinMerger(PerFileMerger):
            def file_matches(self, params):
                return params.this_path == "a"

            def merge_matching(self, params):
                lines = [
                    this if this == other else this[:-1] + b"+" + other
                    for this, other in zip(params.this_lines, params.other_lines)
                ]
                return "success", lines

        self.install_hook(JoinMerger)
        merged, conflicts = self.merge_patches(
            *[diff("5", new, 4, "4", "6") for new in ("five", "V", "FIVE")]
        )
        self.assertEqual([], conflicts)
        self.assertEqual(["-5", "+V+FIVE"], merged.splitlines()[6:8])
