#    test_new_upstream.py -- Tests for deb-new-upstream.
#    Copyright (C) 2026 Jelmer Vernooĳ <jelmer@jelmer.uk>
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
#    Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301  USA
#

import json
import os

from ....tests import TestCaseWithTransport
from ..new_upstream import main


class DebcargoTests(TestCaseWithTransport):
    def test_debcargo_package(self):
        tree = self.make_branch_and_tree(".")
        self.build_tree_contents(
            [
                ("src/",),
                ("src/foo/",),
                ("src/foo/debian/",),
                ("src/foo/debian/debcargo.toml", b"overlay = '.'\n"),
                (
                    "src/foo/debian/changelog",
                    (
                        b"rust-foo (0.1.0-1) unstable; urgency=medium\n\n"
                        b"  * Initial release.\n\n"
                        b" -- Joe Example <joe@example.com>  "
                        b"Thu, 24 Dec 2026 12:00:00 +0000\n"
                    ),
                ),
            ]
        )
        tree.smart_add(["src"])
        revid = tree.commit("Add foo")
        result_path = os.path.join(self.test_dir, "result.json")
        self.overrideEnv("SVP_API", "1")
        self.overrideEnv("SVP_RESULT", result_path)
        os.chdir("src/foo")
        self.assertEqual(1, main([]))
        with open(result_path) as f:
            result = json.load(f)
        del result["versions"]
        self.assertEqual(
            {
                "result_code": "unsupported-debcargo-package",
                "hint": None,
                "transient": False,
                "stage": None,
                "description": "Package uses debcargo; "
                "the upstream source is not kept in the packaging branch",
                "details": None,
                "context": {},
            },
            result,
        )
        self.assertEqual(revid, tree.last_revision())
