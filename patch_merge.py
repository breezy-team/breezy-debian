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
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Optional

from breezy.controldir import ControlDir, format_registry
from breezy.merge import Merge3Merger
from breezy.textfile import check_text_lines
from breezy.tree import Tree, find_previous_path
from dulwich.index import blob_from_path_and_stat, cleanup_mode, commit_tree
from dulwich.objects import Blob, Commit
from merge3 import Merge3
from patiencediff import PatienceSequenceMatcher

HEADER_END = re.compile(rb"^(diff |Index: |--- [^\n]*\n\+\+\+ )", re.M)

# Directories that aren't part of the source
EXCLUDED = frozenset([".bzr", ".git", ".pc"])

# Paths with the mode and Git SHA of the contents
Entries = dict[str, tuple[int, bytes]]


class PatchMergeConflict(Exception):
    """A patch can't be ported automatically."""

    def __init__(self, path: Optional[str], reason: str):
        """Create a conflict.

        Args:
          path: the file that has a problem; None for the patch as a whole
          reason: description of the problem
        """
        super().__init__(reason if path is None else f"{path}: {reason}")
        self.path = path
        self.reason = reason


def _moved_to(path: str, base: Entries, new: Entries) -> Optional[str]:
    """Find a new file that a file that is gone may have been moved to."""
    if path in ("setup.py", "setup.cfg") and "pyproject.toml" in new:
        return "pyproject.toml"

    def stem(path):
        return os.path.basename(path).split(".")[0]

    for candidate in sorted(new):
        if candidate in base or candidate.startswith("debian/"):
            continue
        if stem(candidate) == stem(path):
            return candidate
    return None


def _line_changes(old: list[bytes], new: list[bytes]) -> tuple[Counter, Counter]:
    """Return the lines that were removed and added, ignoring empty lines."""
    before = Counter(line for line in old if line.strip())
    after = Counter(line for line in new if line.strip())
    return before - after, after - before


def _is_present(base: list[bytes], new: list[bytes], patched: list[bytes]) -> bool:
    """Check whether upstream has made the same changes as a patch, among others."""
    removed, added = _line_changes(base, patched)
    upstream_removed, upstream_added = _line_changes(base, new)
    # If a patch only removes lines, then upstream may have replaced them with
    # something that has to be removed as well.
    return bool(added) and added <= upstream_added and removed <= upstream_removed


class _PatchedSourceMerger(Merge3Merger):
    """Merger that ignores conflicts about changes that upstream has made too."""

    def text_merge(self, trans_id, paths):
        base, patched, new = [
            self.get_lines(tree, path)
            for tree, path in zip(
                (self.base_tree, self.other_tree, self.this_tree), paths
            )
        ]
        for lines in (base, patched, new):
            check_text_lines(lines)
        groups = Merge3(
            base, new, patched, sequence_matcher=PatienceSequenceMatcher
        ).merge_groups()
        merged = []
        for kind, *sides in groups:
            if kind != "conflict":
                merged += sides[0]
            elif _is_present(*sides):
                merged += sides[1]
            else:
                super().text_merge(trans_id, paths)
                return
        self.tt.create_file(merged, trans_id)


class _SourceStore:
    """A scratch Git repository, for merging directories with Breezy."""

    def __init__(self, path: str):
        controldir = ControlDir.create(
            path, format=format_registry.make_controldir("git-bare")
        )
        self._repository = controldir.create_repository()
        self.branch = controldir.create_branch()
        self._store = self._repository._git.object_store

    def add_directory(self, directory: str) -> Entries:
        entries = {}
        blobs = []
        for dirpath, dirnames, filenames in os.walk(directory):
            if dirpath == directory:
                dirnames[:] = [d for d in dirnames if d not in EXCLUDED]
            links = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
            for name in filenames + links:
                full_path = os.path.join(dirpath, name)
                st = os.lstat(full_path)
                blob = blob_from_path_and_stat(os.fsencode(full_path), st)
                entries[os.path.relpath(full_path, directory)] = (
                    cleanup_mode(st.st_mode),
                    blob.id,
                )
                if blob.id not in self._store:
                    blobs.append((blob, None))
        self._store.add_objects(blobs)
        return entries

    def add_blob(self, contents: bytes) -> bytes:
        blob = Blob.from_string(contents)
        self._store.add_object(blob)
        return blob.id

    def get_blob(self, sha: bytes) -> bytes:
        return self._store[sha].data

    def tree(self, entries: Entries) -> Tree:
        commit = Commit()
        commit.tree = commit_tree(
            self._store,
            [(os.fsencode(path), sha, mode) for path, (mode, sha) in entries.items()],
        )
        commit.author = commit.committer = b"breezy-debian <>"
        commit.author_time = commit.commit_time = 0
        commit.author_timezone = commit.commit_timezone = 0
        commit.message = b""
        self._store.add_object(commit)
        return self._repository.revision_tree(
            self._repository.lookup_foreign_revision_id(commit.id)
        )


class PatchMerger:
    """Ports patches from the old version of the source to the new one.

    Each patch is applied to the old source. Breezy then merges that change into
    the new source, which follows renames and uses the installed file mergers.

    This is a context manager.
    """

    def __init__(
        self,
        unpack_old: Callable[[str], None],
        patches: Iterator[tuple[str, bytes]],
    ):
        """Create a merger.

        Args:
          unpack_old: creates a directory with the old source, without patches
            applied; only called if there is something to port
          patches: names and contents of the patches for the old source, in order
        """
        self._unpack_old = unpack_old
        self._patches = iter(patches)

    def __enter__(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self._old = os.path.join(self._tempdir.name, "old")
        self._sources: Optional[_SourceStore] = None
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._tempdir.cleanup()
        return False

    def _apply(self, patch: bytes) -> None:
        """Apply a patch to the old source."""
        proc = subprocess.run(
            ["patch", "-p1", "-f", "-s", "-E", "-r-", "--no-backup-if-mismatch"],
            cwd=self._old,
            input=patch,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if proc.returncode != 0:
            raise PatchMergeConflict(None, "does not apply to the old version either")

    def merge(self, name: str, source_dir: str) -> Optional[bytes]:
        """Port a patch.

        Args:
          name: name of the patch; patches have to be ported in order
          source_dir: the new source, with the earlier patches applied
        Returns: the new patch, or None if there is nothing left to change
        Raises:
          PatchMergeConflict: if a person has to look at it
        """
        if self._sources is None:
            self._unpack_old(self._old)
            store_path = os.path.join(self._tempdir.name, "store")
            os.mkdir(store_path)
            self._sources = _SourceStore(store_path)
        for old_name, patch in self._patches:
            if old_name == name:
                break
            self._apply(patch)
        else:
            raise PatchMergeConflict(None, "not in the old version")
        base = self._sources.add_directory(self._old)
        self._apply(patch)
        patched = self._sources.add_directory(self._old)
        if base == patched:
            raise PatchMergeConflict(None, "does not change any files")
        diff = self._merge(base, patched, self._sources.add_directory(source_dir))
        if not diff:
            return None
        m = HEADER_END.search(patch)
        assert m is not None
        return patch[: m.start()] + diff

    def _merge(self, base: Entries, patched: Entries, new: Entries) -> bytes:
        """Merge the changes from base to patched into new.

        Returns: the changes this makes to new, as a diff
        """
        assert self._sources is not None
        new_tree = self._sources.tree(new)
        base_tree = self._sources.tree(base)
        for path in [p for p in base if base[p] != patched.get(p)]:
            if path in new:
                if path not in patched:
                    # Delete it, even if upstream has changed it.
                    base[path] = new[path]
            elif find_previous_path(base_tree, new_tree, path) is None:
                moved = _moved_to(path, base, new)
                if moved is not None and path in patched:
                    raise PatchMergeConflict(path, f"may have been moved to {moved}")
                # There is nothing left to patch.
                del base[path]
                patched.pop(path, None)
        for path in patched:
            if path in new and path not in base:
                # If it is similar to another file, then Breezy would see it as a
                # copy, and overwrite what upstream has added.
                base[path] = (new[path][0], self._sources.add_blob(b""))
        base_tree = self._sources.tree(base)
        patched_tree = self._sources.tree(patched)
        with base_tree.lock_read(), patched_tree.lock_read(), new_tree.lock_read():
            merger = _PatchedSourceMerger(
                new_tree,
                new_tree,
                base_tree,
                patched_tree,
                this_branch=self._sources.branch,
                do_merge=False,
            )
            transform = merger.make_preview_transform()
            try:
                if merger.cooked_conflicts:
                    raise PatchMergeConflict(
                        merger.cooked_conflicts[0].path, "conflicting changes"
                    )
                return self._diff(new_tree, transform.get_preview_tree())
            finally:
                transform.finalize()

    def _diff(self, old: Tree, new: Tree) -> bytes:
        """Return the differences between two trees, in a format quilt supports."""
        ret = []
        for change in new.iter_changes(old):
            old_path, new_path = change.path
            if "symlink" in change.kind:
                raise PatchMergeConflict(new_path or old_path, "is a symbolic link")
            if None not in change.path and change.executable[0] != change.executable[1]:
                raise PatchMergeConflict(new_path, "changes the mode of the file")
            contents = [
                tree.get_file_text(path) if kind == "file" else None
                for tree, path, kind in zip((old, new), change.path, change.kind)
            ]
            if old_path == new_path or None in change.path:
                ret.append(self._diff_file(new_path or old_path, *contents))
            else:
                ret.append(self._diff_file(old_path, contents[0], None))
                ret.append(self._diff_file(new_path, None, contents[1]))
        return b"".join(ret)

    def _diff_file(
        self, path: str, old: Optional[bytes], new: Optional[bytes]
    ) -> bytes:
        if old == new:
            return b""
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
