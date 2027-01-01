"""Tests for deb-import-uncommitted."""

from debian.changelog import Changelog, Version

from ....tests import TestCase
from ..import_uncommitted import (
    TreeVersionNotInArchiveChangelog,
    find_missing_versions,
)


def changelog(*entries):
    return Changelog(
        "\n".join(
            f"foo ({version}) {distribution}; urgency=medium\n\n  * Change.\n\n"
            " -- Joe Example <joe@example.com>  Fri, 01 Jan 2027 00:00:00 +0000\n"
            for version, distribution in entries
        )
    )


class FindMissingVersionsTests(TestCase):
    def test_missing(self):
        archive = changelog(("1.1-1", "unstable"), ("1.0-1", "unstable"))
        tree = changelog(("1.0-1", "unstable"))
        self.assertEqual(
            [Version("1.1-1")], find_missing_versions(archive, Version("1.0-1"), tree)
        )

    def test_tree_is_newer(self):
        archive = changelog(("1.0-1", "unstable"))
        tree = changelog(("1.1-1", "unstable"), ("1.0-1", "unstable"))
        self.assertEqual([], find_missing_versions(archive, Version("1.1-1"), tree))

    def test_diverged(self):
        archive = changelog(("1.0-2", "unstable"), ("1.0-1", "unstable"))
        tree = changelog(("1.1-1", "unstable"), ("1.0-1", "unstable"))
        self.assertRaises(
            TreeVersionNotInArchiveChangelog,
            find_missing_versions,
            archive,
            Version("1.1-1"),
            tree,
        )

    def test_archive_version_unreleased_in_tree(self):
        archive = changelog(("1.0-2", "unstable"), ("1.0-1", "unstable"))
        tree = changelog(
            ("1.1-1", "unstable"), ("1.0-2", "UNRELEASED"), ("1.0-1", "unstable")
        )
        self.assertRaises(
            TreeVersionNotInArchiveChangelog,
            find_missing_versions,
            archive,
            Version("1.1-1"),
            tree,
        )
