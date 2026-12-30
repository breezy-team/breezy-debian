#    patch_merge.py -- Porting patches to a new version of the source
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

"""Porting patches to a new version of the source, with three-way merges.

This handles changes that patch(1) can't, since it only sees the context in the
patch rather than what upstream changed.
"""

import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from typing import Optional

from merge3 import Merge3

from ...merge import Merge3Merger, MergeFileHookParams, Merger
from ...workingtree import WorkingTree

HEADER_END = re.compile(rb"^(diff |Index: |--- [^\n]*\n\+\+\+ )", re.M)


class PatchMergeConflict(Exception):
    """A patch can't be ported automatically."""

    def __init__(self, path: str, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def patched_paths(patch: bytes) -> list[str]:
    """Return the paths, without the first component, that a patch changes."""

    def path(line: bytes) -> Optional[str]:
        name = line[4:].split(b"\t")[0].strip().decode()
        return None if name == "/dev/null" else name.partition("/")[2]

    paths = []
    lines = patch.splitlines()
    for old, new in zip(lines, lines[1:]):
        if old.startswith(b"--- ") and new.startswith(b"+++ "):
            name = path(new) or path(old)
            if name and name not in paths:
                paths.append(name)
    return paths


def merge_with_hooks(
    tree: WorkingTree, path: str, base: bytes, patched: bytes, ours: bytes
) -> bytes:
    """Apply the changes from base to patched to ours, with Breezy's file mergers.

    Raises:
      PatchMergeConflict: if there is no merger for the file, or it has conflicts
    """
    # The mergers only use this for the configuration of the branch.
    merger = Merge3Merger(
        tree, tree, tree, tree, this_branch=tree.branch, do_merge=False
    )
    params = MergeFileHookParams(
        merger, (path, path, path), None, "file", "file", "conflict"
    )
    params.base_lines = base.splitlines(True)
    params.this_lines = ours.splitlines(True)
    params.other_lines = patched.splitlines(True)
    for factory in Merger.hooks["merge_file_content"]:
        hook = factory(merger)
        if hook is None:
            continue
        status, lines = hook.merge_contents(params)
        if status == "success":
            return b"".join(lines)
        if status != "not_applicable":
            break
    raise PatchMergeConflict(path, "conflicting changes")


def merge_file(
    tree: WorkingTree, path: str, base: bytes, patched: bytes, ours: bytes
) -> bytes:
    """Apply the changes from base to patched to ours.

    Raises:
      PatchMergeConflict: if they conflict with the changes from base to ours
    """
    merge = Merge3(*[x.splitlines(True) for x in (base, ours, patched)])
    if not any(region[0] == "conflict" for region in merge.merge_regions()):
        return b"".join(merge.merge_lines())
    return merge_with_hooks(tree, path, base, patched, ours)


def read_file(directory: str, path: str) -> Optional[bytes]:
    try:
        with open(os.path.join(directory, path), "rb") as f:
            return f.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def lazy_reader(
    directory: str, unpack: Callable[[str], None]
) -> Callable[[str], Optional[bytes]]:
    """Return a function reading files from a source that is unpacked if needed."""

    def read(path: str) -> Optional[bytes]:
        if not os.path.exists(directory):
            unpack(directory)
        return read_file(directory, path)

    return read


def _write(directory: str, path: str, contents: bytes) -> None:
    full_path = os.path.join(directory, path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "wb") as f:
        f.write(contents)


def _moved_to(path: str, source_dir: str, read_old) -> Optional[str]:
    """Find a new file that a file that is gone may have been moved to."""
    if path in ("setup.py", "setup.cfg") and os.path.exists(
        os.path.join(source_dir, "pyproject.toml")
    ):
        return "pyproject.toml"

    def stem(name):
        return os.path.basename(name).split(".")[0]

    for dirpath, dirnames, filenames in os.walk(source_dir):
        dirnames[:] = [
            d for d in dirnames if d not in (".git", ".bzr", ".pc", "debian")
        ]
        for name in filenames:
            candidate = os.path.relpath(os.path.join(dirpath, name), source_dir)
            if stem(name) == stem(path) and read_old(candidate) is None:
                return candidate
    return None


class PatchMerger:
    """Ports patches from the old version of the source to the new one.

    This is a context manager.
    """

    def __init__(
        self,
        tree: WorkingTree,
        read_old: Callable[[str], Optional[bytes]],
        patches: Iterator[tuple[str, bytes]],
    ):
        """Create a merger.

        Args:
          tree: the packaging, which can have configuration for merging files
          read_old: returns the contents of a file in the old source, without
            patches applied; None if there is no such file
          patches: names and contents of the patches for the old source, in order
        """
        self._tree = tree
        self._read_old = read_old
        self._patches = iter(patches)

    def __enter__(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self._base = os.path.join(self._tempdir.name, "base")
        os.mkdir(self._base)
        self._loaded: set[str] = set()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._tempdir.cleanup()
        return False

    def _apply(self, name: str, patch: bytes) -> dict[str, tuple]:
        """Apply a patch to the old source.

        Returns: contents before and after, by path
        """
        paths = patched_paths(patch)
        for path in paths:
            if os.path.isabs(path) or ".." in path.split("/"):
                raise PatchMergeConflict(path, "outside of the source")
            if path not in self._loaded:
                self._loaded.add(path)
                contents = self._read_old(path)
                if contents is not None:
                    _write(self._base, path, contents)
        before = {path: read_file(self._base, path) for path in paths}
        proc = subprocess.run(
            ["patch", "-p1", "-f", "-s", "-E", "-r-", "--no-backup-if-mismatch"],
            cwd=self._base,
            input=patch,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if proc.returncode != 0:
            raise PatchMergeConflict(name, "does not apply to the old version either")
        return {path: (before[path], read_file(self._base, path)) for path in paths}

    def merge(self, name: str, source_dir: str) -> Optional[bytes]:
        """Port a patch.

        Args:
          name: name of the patch; patches have to be ported in order
          source_dir: the new source, with the earlier patches applied
        Returns: the new patch, or None if there is nothing left to change
        Raises:
          PatchMergeConflict: if a person has to look at it
        """
        for old_name, patch in self._patches:
            changes = self._apply(old_name, patch)
            if old_name == name:
                break
        else:
            raise PatchMergeConflict(name, "not in the old version")
        if not changes:
            raise PatchMergeConflict(name, "no changes to the contents of files")

        diffs = []
        for path, (base, patched) in changes.items():
            ours = read_file(source_dir, path)
            if ours is None and base is not None:
                moved = _moved_to(path, source_dir, self._read_old)
                if moved is not None and patched is not None:
                    raise PatchMergeConflict(path, f"may have been moved to {moved}")
                continue
            if patched is None:
                merged = None
            elif base is None:
                if ours not in (None, patched):
                    raise PatchMergeConflict(path, "now exists upstream")
                merged = patched
            else:
                assert ours is not None
                merged = merge_file(self._tree, path, base, patched, ours)
            if merged != ours:
                diffs.append(self._diff(path, ours, merged))
        if not diffs:
            return None
        m = HEADER_END.search(patch)
        assert m is not None
        return patch[: m.start()] + b"".join(diffs)

    def _diff(self, path: str, old: Optional[bytes], new: Optional[bytes]) -> bytes:
        args = []
        for prefix, contents in [("a", old), ("b", new)]:
            filename = os.path.join(self._tempdir.name, "diff-" + prefix)
            with open(filename, "wb") as f:
                f.write(contents or b"")
            label = "/dev/null" if contents is None else f"{prefix}/{path}"
            args.append((label, filename))
        proc = subprocess.run(
            ["diff", "-u"]
            + [x for label, _ in args for x in ("--label", label)]
            + [filename for _, filename in args],
            stdout=subprocess.PIPE,
        )
        if proc.returncode != 1:
            raise PatchMergeConflict(path, "unable to create a diff")
        return proc.stdout
