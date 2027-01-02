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

import logging
import os
import re
import shutil
from collections.abc import Callable, Iterator
from functools import partial
from typing import Optional

from debmutate.changelog import ChangelogEditor
from breezy.commit import PointlessCommit
from breezy.export import export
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

from .patch_merge import PatchMergeConflict, PatchMerger
from .upstream import MissingUpstreamTarball

PATCHES_DIR = "debian/patches"


class QuiltPatchPushFailure(Exception):
    def __init__(self, patch_name, actual_error):
        self.patch_name = patch_name
        self.actual_error = actual_error


class QuiltPatchDoesNotApply(Exception):
    def __init__(self, patch_name, error_lines):
        self.patch_name = patch_name
        self.error_lines = error_lines


class QuiltPatchPortFailure(Exception):
    """A patch no longer applies, and can't be ported to the new version."""

    def __init__(self, patch_name: str, reason: str):
        super().__init__(f"Unable to port patch {patch_name}: {reason}")
        self.patch_name = patch_name
        self.reason = reason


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


def applies_exactly(package_dir: str, name: str) -> bool:
    """Check whether a patch can be applied without any fuzz."""
    kwargs = {"working_dir": package_dir, "patches_dir": PATCHES_DIR}
    try:
        run_quilt(["push", "--fuzz=0", name], **kwargs)
    except QuiltError:
        return False
    run_quilt(["pop"], **kwargs)
    return True


def drop_patch(local_tree: Tree, subpath: str, name: str) -> list[str]:
    """Remove a patch that isn't applied.

    Returns: list of changed paths
    """
    quilt_delete(local_tree.abspath(subpath), name, PATCHES_DIR, remove=True)
    patches_path = os.path.join(subpath, PATCHES_DIR)
    series_path = os.path.join(patches_path, "series")
    paths = [series_path, os.path.join(patches_path, name)]
    if quilt_series(local_tree, series_path):
        return paths
    # quilt leaves an empty series file behind
    local_tree.remove([series_path], keep_files=True)
    os.unlink(local_tree.abspath(series_path))
    if not os.listdir(local_tree.abspath(patches_path)):
        if local_tree.is_versioned(patches_path):
            local_tree.remove([patches_path], keep_files=True)
        os.rmdir(local_tree.abspath(patches_path))
        paths.append(patches_path)
    return paths


def old_patches(old_tree: Tree, subpath: str = "") -> Iterator[tuple[str, bytes]]:
    """Return the names and contents of the patches in a packaging tree."""
    patches_path = os.path.join(subpath, "debian/patches")
    series = old_tree.get_file_lines(os.path.join(patches_path, "series"))
    for line in series:
        words = line.decode().partition("#")[0].split()
        # TODO(jelmer): Support other options, i.e. -p0.
        if words and words[1:] in ([], ["-p1"]):
            yield (
                words[0],
                old_tree.get_file_text(os.path.join(patches_path, words[0])),
            )


def _push_and_refresh(package_dir: str, name: str) -> None:
    try:
        quilt_push(package_dir, name, PATCHES_DIR, refresh=True)
    except QuiltError as e:
        if re.search(
            r"can be reverse-applied$|does not apply \(enforce with -f\)$",
            e.stdout.rstrip(),
        ):
            raise QuiltPatchDoesNotApply(name, e) from e
        raise QuiltPatchPushFailure(name, e) from e


def refresh_quilt_patches(
    local_tree: Tree,
    old_tree: Tree,
    committer: Optional[str] = None,
    subpath: str = "",
    applied_upstream: Optional[Callable[[bytes], bool]] = None,
    update_changelog: bool = True,
) -> None:
    """Refresh the patches in a tree that has the upstream source.

    Args:
      old_tree: tree with the previous version, used to port patches that no
        longer apply
      applied_upstream: checks whether upstream has applied a patch, so that it
        can be dropped if it no longer applies
      update_changelog: whether to add changelog entries for patches that are
        ported or dropped
    """
    package_dir = local_tree.abspath(subpath)
    patches_path = os.path.join(subpath, PATCHES_DIR)
    quilt_upgrade(package_dir)
    changelog_path = os.path.join(subpath, "debian/changelog")
    with PatchMerger(
        partial(export, old_tree, format="dir", subdir=subpath or None),
        old_patches(old_tree, subpath),
    ) as merger:
        for name in quilt_unapplied(package_dir, PATCHES_DIR):
            contents = None
            # If it still applies then upstream may have reverted it.
            if (
                applied_upstream is not None
                and applied_upstream(
                    local_tree.get_file_text(os.path.join(patches_path, name))
                )
                and not applies_exactly(package_dir, name)
            ):
                reason = "applied upstream"
            else:
                try:
                    _push_and_refresh(package_dir, name)
                    continue
                except QuiltPatchDoesNotApply:
                    pass
                if reverse_applies_exactly(package_dir, name):
                    reason = "present upstream"
                else:
                    contents = _port_patch(merger, name, package_dir)
                    reason = "no longer needed"
            if contents is None:
                description = _dropped(name, reason)
                paths = drop_patch(local_tree, subpath, name)
            else:
                description = _ported(name)
                paths = [os.path.join(patches_path, name)]
                local_tree.put_file_bytes_non_atomic(paths[0], contents)
                _push_and_refresh(package_dir, name)
            if update_changelog:
                with ChangelogEditor(local_tree.abspath(changelog_path)) as cl:
                    cl.add_entry([description])
                paths.append(changelog_path)
            local_tree.commit(description, committer=committer, specific_files=paths)
    if local_tree.has_filename(os.path.join(patches_path, "series")):
        quilt_pop_all(package_dir, PATCHES_DIR)
    try:
        local_tree.commit(
            "Refresh patches.", committer=committer, allow_pointless=False
        )
    except PointlessCommit:
        pass


def _dropped(name: str, reason: str) -> str:
    return f"Drop patch {name}, {reason}."


def _ported(name: str) -> str:
    return f"Port patch {name} to the new upstream version."


def _port_patch(merger: PatchMerger, name: str, source_dir: str) -> Optional[bytes]:
    try:
        contents = merger.merge(name, source_dir)
    except (PatchMergeConflict, MissingUpstreamTarball) as e:
        raise QuiltPatchPortFailure(name, str(e)) from e
    if contents is not None:
        logging.info("Ported %s to the new version.", name)
    return contents


def refresh_patches(
    patches_path: str,
    source_dir: str,
    merger: PatchMerger,
    applied_upstream: Optional[Callable[[bytes], bool]] = None,
) -> dict[str, str]:
    """Refresh patches of a package that doesn't contain the upstream source.

    Patches are only changed if they don't apply without fuzz, which
    dpkg-source refuses.

    Args:
      patches_path: Directory with the patches; only changed if all is well
      source_dir: Directory with the unpacked source
      merger: used to port patches that no longer apply
      applied_upstream: checks whether upstream has applied a patch, so that it
        can be dropped if it no longer applies
    Returns: changelog lines for the patches that were ported or dropped, by name
    Raises:
      QuiltPatchPortFailure: if a patch no longer applies and can't be ported
    """
    new_patches_path = os.path.join(source_dir, PATCHES_DIR)
    shutil.copytree(patches_path, new_patches_path)
    quilt = partial(run_quilt, working_dir=source_dir, patches_dir=PATCHES_DIR)
    changes = {}
    dropped = []
    refreshed = []
    for name in quilt_unapplied(source_dir, PATCHES_DIR):
        try:
            quilt(["push", "--fuzz=0", name])
            continue
        except QuiltError as e:
            if e.stdout.rstrip().endswith("can be reverse-applied"):
                quilt_delete(source_dir, name, PATCHES_DIR, remove=True)
                dropped.append(name)
                changes[name] = _dropped(name, "present upstream")
                continue
        if applied_upstream is not None:
            with open(os.path.join(new_patches_path, name), "rb") as f:
                patch = f.read()
            if applied_upstream(patch):
                quilt_delete(source_dir, name, PATCHES_DIR, remove=True)
                dropped.append(name)
                changes[name] = _dropped(name, "applied upstream")
                continue
        try:
            quilt(["push", name])
        except QuiltError:
            contents = _port_patch(merger, name, source_dir)
            if contents is None:
                quilt_delete(source_dir, name, PATCHES_DIR, remove=True)
                dropped.append(name)
                changes[name] = _dropped(name, "no longer needed")
                continue
            with open(os.path.join(new_patches_path, name), "wb") as f:
                f.write(contents)
            quilt(["push", name])
            changes[name] = _ported(name)
        quilt(["refresh", "-p", "ab", "--no-index"])
        refreshed.append(name)

    for name in refreshed:
        shutil.copyfile(
            os.path.join(new_patches_path, name), os.path.join(patches_path, name)
        )
    for name in dropped:
        os.unlink(os.path.join(patches_path, name))
    if dropped:
        series_path = os.path.join(patches_path, "series")
        shutil.copyfile(os.path.join(new_patches_path, "series"), series_path)
        if os.path.getsize(series_path) == 0:
            os.unlink(series_path)
        if not os.listdir(patches_path):
            os.rmdir(patches_path)
    return changes
