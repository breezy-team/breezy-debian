#    merge_patches.py -- Merging of quilt patches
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

"""Merge quilt patches by merging the source files that they change.

The source with and without the patch is merged separately, and the difference
between the two is the merged patch.
"""

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from io import BytesIO
from typing import Optional

from merge3 import Merge3

from ...diff import internal_diff
from ...merge import MergeFileHookParams, PerFileMerger
from ...trace import mutter
from ...tree import Tree

# The root of the package, the directory with patches, and the name of the patch
PATCH_PATH = re.compile(r"((?:.*/)?)(debian/patches/)(?!series$)(.+)")
FILE_START = re.compile(rb"diff -|Index: ")
HUNK = re.compile(rb"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
UNSUPPORTED = re.compile(
    rb"^(old mode|rename from|copy from|GIT binary patch|Binary files)", re.M
)


class PatchMergeConflict(Exception):
    """The patches can't be merged automatically."""


@dataclass
class FileDiff:
    """The changes to a single file."""

    # Everything before the first hunk
    header: bytes
    hunks: bytes


@dataclass
class ParsedPatch:
    header: bytes
    files: dict[str, FileDiff]
    trailer: bytes


@dataclass
class Side:
    """One of the versions that are merged."""

    patch: ParsedPatch
    # Contents of files without and with the patch; None if there is no such file
    before: dict[str, Optional[bytes]]
    after: dict[str, Optional[bytes]]

    def states(self, path: str) -> tuple[Optional[bytes], Optional[bytes]]:
        return self.before[path], self.after[path]


def _lines(contents: bytes) -> list[bytes]:
    # Unlike splitlines(), this doesn't split on carriage returns.
    return BytesIO(contents).readlines()


def _changed_path(old: bytes, new: bytes) -> str:
    """Return the path that a pair of --- and +++ lines is about."""
    names = [line[4:].split(b"\t")[0].strip().decode() for line in (new, old)]
    path = next((n for n in names if n != "/dev/null"), "").partition("/")[2]
    if not path or os.path.isabs(path) or ".." in path.split("/"):
        raise PatchMergeConflict(f"unsupported file name: {names[0]}")
    return path


def _hunk_end(lines: list[bytes], start: int) -> int:
    """Return the index of the line after the hunk that starts at a line."""
    m = HUNK.match(lines[start])
    assert m is not None
    old, new = (1 if count is None else int(count) for count in m.groups())
    i = start + 1
    while old > 0 or new > 0:
        if i == len(lines):
            raise PatchMergeConflict("incomplete hunk")
        kind = lines[i][:1]
        if kind not in b" +-\\\n\r\t":
            raise PatchMergeConflict("malformed hunk")
        old -= kind not in b"+\\"
        new -= kind not in b"-\\"
        i += 1
    if i < len(lines) and lines[i].startswith(b"\\"):
        i += 1
    return i


def parse_patch(patch: bytes) -> ParsedPatch:
    """Split a patch into its header, the changes to each file, and the rest."""
    if UNSUPPORTED.search(patch):
        raise PatchMergeConflict("changes more than the contents of text files")
    lines = _lines(patch)
    header = None
    files: dict[str, FileDiff] = {}
    start = i = 0
    while i + 2 < len(lines):
        if not (
            lines[i].startswith(b"--- ")
            and lines[i + 1].startswith(b"+++ ")
            and HUNK.match(lines[i + 2])
        ):
            i += 1
            continue
        path = _changed_path(lines[i], lines[i + 1])
        if path in files:
            raise PatchMergeConflict(f"changes {path} more than once")
        if header is None:
            start = next((j for j in range(i) if FILE_START.match(lines[j])), i)
            header = b"".join(lines[:start])
        hunks = end = i + 2
        while end < len(lines) and HUNK.match(lines[end]):
            end = _hunk_end(lines, end)
        files[path] = FileDiff(b"".join(lines[start:hunks]), b"".join(lines[hunks:end]))
        start = i = end
    if header is None:
        raise PatchMergeConflict("no changes to files")
    return ParsedPatch(header, files, b"".join(lines[start:]))


def merge_text(base: bytes, this: bytes, other: bytes) -> bytes:
    """Merge by line.

    Raises:
      PatchMergeConflict: if there are conflicts
    """
    merge = Merge3(_lines(base), _lines(this), _lines(other))
    if any(region[0] == "conflict" for region in merge.merge_regions()):
        raise PatchMergeConflict("conflicting changes")
    return b"".join(merge.merge_lines())


def previous_patches(tree: Tree, patches_dir: str, name: str) -> list[bytes]:
    """Return the patches that are applied before a patch."""
    patches = []
    for line in tree.get_file_lines(patches_dir + "series"):
        words = line.decode().partition("#")[0].split()
        if not words:
            continue
        # TODO(jelmer): Support other options, i.e. -p0.
        if words[1:] not in ([], ["-p1"]):
            raise PatchMergeConflict(f"unsupported options for {words[0]}")
        if words[0] == name:
            return patches
        patches.append(tree.get_file_text(patches_dir + words[0]))
    raise PatchMergeConflict(f"{name} is not in the series")


class PatchedSource:
    """The files of a source that are changed by patches."""

    def __init__(self, tree: Tree, root: str, directory: str):
        self._tree = tree
        self._root = root
        self._directory = directory
        self._loaded: set[str] = set()

    def _load(self, path: str) -> None:
        if path in self._loaded:
            return
        self._loaded.add(path)
        tree_path = self._root + path
        if not self._tree.has_filename(tree_path):
            return
        if self._tree.kind(tree_path) != "file":
            raise PatchMergeConflict(f"{path} is not a regular file")
        full_path = os.path.join(self._directory, path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(self._tree.get_file_text(tree_path))

    def read(self, path: str) -> Optional[bytes]:
        self._load(path)
        try:
            with open(os.path.join(self._directory, path), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def apply(self, patch: bytes) -> None:
        for path in parse_patch(patch).files:
            self._load(path)
        # Like dpkg-source, don't allow any fuzz.
        proc = subprocess.run(
            ["patch", "-p1", "-F0", "-f", "-s", "-E", "-r-"]
            + ["--no-backup-if-mismatch"],
            cwd=self._directory,
            input=patch,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if proc.returncode != 0:
            output = proc.stdout.decode(errors="replace").strip()
            raise PatchMergeConflict(f"a patch does not apply: {output}")


class QuiltPatchMerger(PerFileMerger):
    """Merge the patches in debian/patches.

    This needs the upstream source to be in the tree.
    """

    def file_matches(self, params):
        return all(
            path is not None and PATCH_PATH.fullmatch(path)
            for path in (params.base_path, params.this_path, params.other_path)
        )

    def merge_matching(self, params):
        try:
            return "success", _lines(self._merge(params))
        except PatchMergeConflict as e:
            mutter("not merging the source for %s: %s", params.this_path, e)
            return "not_applicable", None

    def _merge(self, params) -> bytes:
        versions = [
            (self.merger.base_tree, params.base_path, b"".join(params.base_lines)),
            (self.merger.this_tree, params.this_path, b"".join(params.this_lines)),
            (self.merger.other_tree, params.other_path, b"".join(params.other_lines)),
        ]
        patches = [parse_patch(contents) for _, _, contents in versions]
        base_patch, this_patch, other_patch = patches
        # In the order of this, so that the merged patch is similar to it.
        paths = list(dict.fromkeys([*this_patch.files, *other_patch.files]))
        base, this, other = (
            self._load_side(tree, path, contents, patch, paths)
            for (tree, path, contents), patch in zip(versions, patches)
        )
        files = [self._merge_file(path, base, this, other) for path in paths]
        if not any(files):
            raise PatchMergeConflict("there are no changes left")
        return b"".join(
            [
                merge_text(base_patch.header, this_patch.header, other_patch.header),
                *files,
                merge_text(base_patch.trailer, this_patch.trailer, other_patch.trailer),
            ]
        )

    def _load_side(self, tree, patch_path, contents, patch, paths) -> Side:
        m = PATCH_PATH.fullmatch(patch_path)
        assert m is not None
        root, patches_dir, name = m.groups()
        with tempfile.TemporaryDirectory(prefix="brz-debian") as td:
            source = PatchedSource(tree, root, td)
            for previous in previous_patches(tree, root + patches_dir, name):
                source.apply(previous)
            before = {path: source.read(path) for path in paths}
            source.apply(contents)
            after = {path: source.read(path) for path in paths}
        return Side(patch, before, after)

    def _merge_file(self, path: str, base: Side, this: Side, other: Side) -> bytes:
        """Merge the changes to a file, and return the diff."""
        before = self._merge_source(
            path, base.before[path], this.before[path], other.before[path]
        )
        after = self._merge_source(
            path, base.after[path], this.after[path], other.after[path]
        )
        if before == after:
            return b""
        for side in (this, other):
            if path in side.patch.files and side.states(path) == (before, after):
                diff = side.patch.files[path]
                return diff.header + diff.hunks
        for side in (this, other):
            # The header says whether the file is added or removed.
            if path in side.patch.files and [
                contents is None for contents in side.states(path)
            ] == [before is None, after is None]:
                header = side.patch.files[path].header
                break
        else:
            raise PatchMergeConflict(f"{path} is added or removed on one side only")
        # The hashes are no longer right.
        header = re.sub(rb"^index [0-9a-f]+\.\.[0-9a-f]+.*\n", b"", header, flags=re.M)
        out = BytesIO()
        internal_diff("old", _lines(before or b""), "new", _lines(after or b""), out)
        # Without the lines with the names, and the empty line at the end
        return header + b"".join(_lines(out.getvalue())[2:-1])

    def _merge_source(
        self,
        path: str,
        base: Optional[bytes],
        this: Optional[bytes],
        other: Optional[bytes],
    ) -> Optional[bytes]:
        if this == other or base == other:
            return this
        if base == this:
            return other
        if base is None or this is None or other is None:
            raise PatchMergeConflict(f"{path} is added or removed on one side only")
        try:
            return merge_text(base, this, other)
        except PatchMergeConflict:
            return self._merge_with_hooks(path, base, this, other)

    def _merge_with_hooks(
        self, path: str, base: bytes, this: bytes, other: bytes
    ) -> bytes:
        """Merge a source file with the other mergers for specific files."""
        params = MergeFileHookParams(
            self.merger, (path, path, path), None, "file", "file", "conflict"
        )
        params.base_lines = _lines(base)
        params.this_lines = _lines(this)
        params.other_lines = _lines(other)
        for hook in self.merger.active_hooks:
            if hook is self.merger:
                # The default, which writes to the tree
                continue
            status, lines = hook.merge_contents(params)
            if status == "success":
                return b"".join(lines)
            if status != "not_applicable":
                break
        raise PatchMergeConflict(f"conflicting changes to {path}")
