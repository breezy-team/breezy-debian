"""Tests for deb-import-uncommitted."""

import json
import os
import subprocess

from ....tests import TestCaseWithTransport
from .. import import_uncommitted
from ..apt_repo import Apt


def changelog(*versions):
    return "\n".join(
        f"foo ({version}) unstable; urgency=medium\n\n  * Change {version}.\n\n"
        " -- Joe Example <joe@example.com>  Fri, 01 Jan 2027 00:00:00 +0000\n"
        for version in versions
    )


class FakeApt(Apt):
    """Archive with a single native package."""

    def __init__(self, *versions):
        self.versions = versions

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def retrieve_source(self, source_name, target_directory, source_version=None):
        os.makedirs("archive/foo/debian")
        with open("archive/foo/debian/changelog", "w") as f:
            f.write(changelog(*self.versions))
        with open("archive/foo/debian/control", "w") as f:
            f.write(
                "Source: foo\nMaintainer: Joe Example <joe@example.com>\n\n"
                "Package: foo\nArchitecture: all\nDescription: foo\n"
            )
        subprocess.check_call(
            ["dpkg-source", "-b", os.path.abspath("archive/foo")],
            cwd=target_directory,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


class GitAttributesTests(TestCaseWithTransport):
    def import_from(self, apt):
        """Import into a tree with git attributes, and return the result code."""
        tree = self.make_branch_and_tree("tree", format="git")
        self.build_tree_contents(
            [
                ("tree/.gitattributes", "* text=auto\n"),
                ("tree/debian/",),
                ("tree/debian/changelog", changelog("1.0")),
            ]
        )
        tree.add([".gitattributes", "debian", "debian/changelog"])
        tree.commit("Package foo")
        self.overrideAttr(import_uncommitted, "LocalApt", lambda: apt)
        self.overrideEnv("SVP_API", "1")
        self.overrideEnv("SVP_RESULT", os.path.abspath("result.json"))
        for name in ["APT_REPOSITORY", "REPOSITORIES", "PACKAGE"]:
            self.overrideEnv(name, None)
        cwd = os.getcwd()
        os.chdir("tree")
        try:
            self.assertEqual(1, import_uncommitted.main([]))
        finally:
            os.chdir(cwd)
        with open("result.json") as f:
            return json.load(f)["result_code"]

    def test_nothing_missing(self):
        self.assertEqual("nothing-to-do", self.import_from(FakeApt("1.0")))

    def test_missing(self):
        self.assertEqual(
            "unsupported-git-attributes", self.import_from(FakeApt("1.1", "1.0"))
        )
