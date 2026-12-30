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
from collections.abc import Callable
from typing import Optional

from debmutate.changelog import ChangelogEditor
from breezy.plugins.debian.changelog import debcommit
from breezy.commit import PointlessCommit
from breezy.tree import Tree

from breezy.plugins.quilt.quilt import (
    QuiltError,
    QuiltPatches,
)
from breezy.plugins.quilt.wrapper import run_quilt


class QuiltPatchPushFailure(Exception):
    def __init__(self, patch_name, actual_error):
        self.patch_name = patch_name
        self.actual_error = actual_error


class QuiltPatchDoesNotApply(Exception):
    def __init__(self, patch_name, error_lines):
        self.patch_name = patch_name
        self.error_lines = error_lines


def reverse_applies_exactly(patches: QuiltPatches, name: str) -> bool:
    """Check whether a patch can be reverse-applied without any fuzz.

    With fuzz, quilt also says so for e.g. a patch that removes something that
    has changed since.
    """
    try:
        run_quilt(
            ["push", "--fuzz=0", name],
            working_dir=patches.tree.basedir,
            patches_dir=patches.patches_dir,
            series_file=patches.series_file,
        )
    except QuiltError as e:
        return e.stdout.rstrip().endswith("can be reverse-applied")
    raise AssertionError(f"{name} applies without fuzz, but not with it")


def applies_exactly(patches: QuiltPatches, name: str) -> bool:
    """Check whether a patch can be applied without any fuzz."""
    kwargs = {
        "working_dir": patches.tree.basedir,
        "patches_dir": patches.patches_dir,
        "series_file": patches.series_file,
    }
    try:
        run_quilt(["push", "--fuzz=0", name], **kwargs)
    except QuiltError:
        return False
    run_quilt(["pop"], **kwargs)
    return True


def _delete_patch(local_tree: Tree, patches: QuiltPatches, name: str) -> list[str]:
    """Delete a patch that isn't applied, and return the changed paths."""
    patches.delete(name, remove=True)
    paths = [patches.series_path, os.path.join(patches.patches_dir, name)]
    if patches.series():
        return paths
    # quilt leaves an empty series file behind
    local_tree.remove([patches.series_path], keep_files=True)
    os.unlink(local_tree.abspath(patches.series_path))
    if not os.listdir(local_tree.abspath(patches.patches_dir)):
        if local_tree.is_versioned(patches.patches_dir):
            local_tree.remove([patches.patches_dir], keep_files=True)
        os.rmdir(local_tree.abspath(patches.patches_dir))
        paths.append(patches.patches_dir)
    return paths


def _drop_patch(
    local_tree: Tree,
    patches: QuiltPatches,
    name: str,
    reason: str,
    committer: Optional[str],
    subpath: str,
) -> None:
    changelog_path = os.path.join(subpath, "debian/changelog")
    paths = _delete_patch(local_tree, patches, name) + [changelog_path]
    with ChangelogEditor(local_tree.abspath(changelog_path)) as cl:
        cl.add_entry([f"Drop patch {name}, {reason}."])
    debcommit(local_tree, committer=committer, subpath=subpath, paths=paths)


def refresh_quilt_patches(
    local_tree: Tree,
    committer: Optional[str] = None,
    subpath: str = "",
    applied_upstream: Optional[Callable[[bytes], bool]] = None,
) -> None:
    """Refresh the patches in a tree.

    Args:
      applied_upstream: checks whether upstream has applied a patch, so that it
        can be dropped if it no longer applies
    """
    # TODO(jelmer):
    # Find patch base branch.
    #   If it exists, rebase it onto the new upstream.
    #   And then run 'gbp pqm export' or similar
    # If not:
    #   Refresh patches against the new upstream revision
    patches = QuiltPatches(local_tree, os.path.join(subpath, "debian/patches"))
    patches.upgrade()
    for name in patches.unapplied():
        # If it still applies then upstream may have reverted it.
        if (
            applied_upstream is not None
            and applied_upstream(
                local_tree.get_file_text(os.path.join(patches.patches_dir, name))
            )
            and not applies_exactly(patches, name)
        ):
            _drop_patch(
                local_tree, patches, name, "applied upstream", committer, subpath
            )
            continue
        try:
            patches.push(name, refresh=True)
        except QuiltError as e:
            lines = e.stdout.splitlines()
            m = re.match("Patch debian/patches/(.*) can be reverse-applied", lines[-1])
            if m:
                assert m.group(1) == name
                if not reverse_applies_exactly(patches, name):
                    raise QuiltPatchDoesNotApply(name, e) from e
                _drop_patch(
                    local_tree, patches, name, "present upstream", committer, subpath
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
    if local_tree.has_filename(os.path.join(subpath, "debian/patches/series")):
        patches.pop_all()
    try:
        local_tree.commit(
            "Refresh patches.", committer=committer, allow_pointless=False
        )
    except PointlessCommit:
        pass
