#!/usr/bin/python3
# Copyright (C) 2018-2022 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""Quilt patch refreshing."""

import os
import re
from typing import Optional

from debmutate.changelog import ChangelogEditor
from breezy.plugins.debian.changelog import debcommit
from breezy.commit import PointlessCommit
from breezy.tree import Tree

from breezy.plugins.quilt.quilt import (
    QuiltError,
)
from breezy.plugins.quilt.wrapper import (
    quilt_delete,
    quilt_pop_all,
    quilt_push,
    quilt_series,
    quilt_unapplied,
    quilt_upgrade,
    run_quilt,
)

PATCHES_DIR = "debian/patches"


class QuiltPatchPushFailure(Exception):
    def __init__(self, patch_name, actual_error):
        self.patch_name = patch_name
        self.actual_error = actual_error


class QuiltPatchDoesNotApply(Exception):
    def __init__(self, patch_name, error_lines):
        self.patch_name = patch_name
        self.error_lines = error_lines


def reverse_applies_exactly(package_dir: str, name: str) -> bool:
    """Check whether a patch can be reverse-applied without any fuzz.

    With fuzz, quilt also says so for e.g. a patch that removes something that
    has changed since.
    """
    try:
        run_quilt(
            ["push", "--fuzz=0", name],
            working_dir=package_dir,
            patches_dir=PATCHES_DIR,
        )
    except QuiltError as e:
        return e.stdout.rstrip().endswith("can be reverse-applied")
    raise AssertionError(f"{name} applies without fuzz, but not with it")


def refresh_quilt_patches(
    local_tree: Tree,
    committer: Optional[str] = None,
    subpath: str = "",
) -> None:
    # TODO(jelmer):
    # Find patch base branch.
    #   If it exists, rebase it onto the new upstream.
    #   And then run 'gbp pqm export' or similar
    # If not:
    #   Refresh patches against the new upstream revision
    package_dir = local_tree.abspath(subpath)
    patches_path = os.path.join(subpath, PATCHES_DIR)
    series_path = os.path.join(patches_path, "series")
    quilt_upgrade(package_dir)
    for name in quilt_unapplied(package_dir, PATCHES_DIR):
        try:
            quilt_push(package_dir, name, PATCHES_DIR, refresh=True)
        except QuiltError as e:
            lines = e.stdout.splitlines()
            m = re.match("Patch debian/patches/(.*) can be reverse-applied", lines[-1])
            if m:
                assert m.group(1) == name
                if not reverse_applies_exactly(package_dir, name):
                    raise QuiltPatchDoesNotApply(name, e) from e
                quilt_delete(package_dir, name, PATCHES_DIR, remove=True)
                paths = [
                    "debian/patches/series",
                    "debian/patches/" + name,
                    "debian/changelog",
                ]
                if not quilt_series(local_tree, series_path):
                    # quilt leaves an empty series file behind
                    local_tree.remove([series_path], keep_files=True)
                    os.unlink(local_tree.abspath(series_path))
                    if not os.listdir(local_tree.abspath(patches_path)):
                        if local_tree.is_versioned(patches_path):
                            local_tree.remove([patches_path], keep_files=True)
                        os.rmdir(local_tree.abspath(patches_path))
                        paths.append("debian/patches")
                with ChangelogEditor(
                    local_tree.abspath(os.path.join(subpath, "debian/changelog"))
                ) as cl:
                    cl.add_entry(["Drop patch %s, present upstream." % name])
                debcommit(
                    local_tree,
                    committer=committer,
                    subpath=subpath,
                    paths=paths,
                )
                continue
            m = re.match(
                r"Patch debian/patches/(.*) does not apply "
                r"\(enforce with -f\)",
                lines[-1],
            )
            if m:
                assert m.group(1) == name
                raise QuiltPatchDoesNotApply(name, e) from e
            raise QuiltPatchPushFailure(name, e) from e
    if local_tree.has_filename(series_path):
        quilt_pop_all(package_dir, PATCHES_DIR)
    try:
        local_tree.commit(
            "Refresh patches.", committer=committer, allow_pointless=False
        )
    except PointlessCommit:
        pass
