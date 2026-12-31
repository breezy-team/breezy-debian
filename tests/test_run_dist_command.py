#    test_run_dist_command.py -- Tests for running dist commands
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

"""Tests for running dist commands."""

import json
import tempfile

from . import BuilddebTestCase
from ..upstream.branch import DistCommandFailed, run_dist_command


class RunDistCommandTests(BuilddebTestCase):
    def run_dist(self, command):
        # Other directories can't be opened as branches in tests
        self.overrideAttr(tempfile, "tempdir", self.test_dir)
        tree = self.make_branch_and_tree("foo", format="git")
        tree.commit("Release 1.0")
        return run_dist_command(tree.basis_tree(), "foo", "1.0", self.test_dir, command)

    def run_failing_dist(self, result):
        self.build_tree_contents([("result.json", json.dumps(result))])
        e = self.assertRaises(
            DistCommandFailed,
            self.run_dist,
            f"cp {self.test_dir}/result.json $DIST_RESULT; exit 1",
        )
        return (e.error, e.kind, e.details)

    def test_details(self):
        details = {"package": "treeio", "minimum_version": None}
        self.assertEqual(
            ("Missing R package: treeio", "missing-r-package", details),
            self.run_failing_dist(
                {
                    "result_code": "missing-r-package",
                    "description": "Missing R package: treeio",
                    "details": details,
                }
            ),
        )

    def test_without_details(self):
        self.assertEqual(
            ("It broke", "command-failed", None),
            self.run_failing_dist(
                {"result_code": "command-failed", "description": "It broke"}
            ),
        )

    def test_unsupported(self):
        self.assertIs(None, self.run_dist("exit 2"))
