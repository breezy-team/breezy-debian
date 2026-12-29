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
import tomllib
from collections.abc import Callable, Iterator
from typing import Any, Optional

from merge3 import Merge3

HEADER_END = re.compile(rb"^(diff |Index: |--- [^\n]*\n\+\+\+ )", re.M)


class PatchMergeConflict(Exception):
    """A patch can't be ported automatically."""

    def __init__(self, path: str, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


class TomlConflict(Exception):
    """Two sets of changes to a TOML document conflict."""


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


def _requirement_bounds(requirement: str) -> tuple[tuple, Optional[tuple]]:
    """Return the first version that a Cargo requirement allows, and its limit."""
    lower: tuple = (0,)
    upper: Optional[tuple] = None
    for part in requirement.split(","):
        part = part.strip()
        if part == "*":
            continue
        m = re.fullmatch(r"(\^|~|=|>=|<=|<|>)?\s*(\d+(?:\.\d+)*)(\.\*)?", part)
        if m is None:
            raise TomlConflict(f"unsupported requirement {requirement!r}")
        op = m.group(1)
        version = tuple(int(x) for x in m.group(2).split("."))
        start: tuple = version
        end: Optional[tuple] = None
        if m.group(3):
            end = version[:-1] + (version[-1] + 1,)
        elif op in (None, "^"):
            i = next((i for i, x in enumerate(version) if x), len(version) - 1)
            end = version[:i] + (version[i] + 1,)
        elif op == "~":
            minor = version[:2]
            end = minor[:-1] + (minor[-1] + 1,)
        elif op == "=":
            end = version + (0, 0, 1)
        elif op == "<":
            start, end = (0,), version
        elif op == "<=":
            start, end = (0,), version + (0, 0, 1)
        lower = max(lower, start)
        if end is not None:
            upper = end if upper is None else min(upper, end)
    return lower, upper


def _requirements_overlap(a: str, b: str) -> bool:
    (a_lower, a_upper), (b_lower, b_upper) = (
        _requirement_bounds(a),
        _requirement_bounds(b),
    )
    return (a_upper is None or b_lower < a_upper) and (
        b_upper is None or a_lower < b_upper
    )


def _is_cargo_requirement(path: tuple[str, ...]) -> bool:
    if len(path) >= 3 and path[-1] == "version":
        path = path[:-1]
    return len(path) >= 2 and path[-2].endswith("dependencies")


def _element_key(value: Any) -> str:
    if isinstance(value, dict):
        return repr([(k, value[k]) for k in ("name", "path") if k in value])
    return repr(value)


def _element_name(value: Any) -> Optional[str]:
    """Return the name in e.g. a Python requirement."""
    if not isinstance(value, str):
        return None
    m = re.match(r"[A-Za-z0-9._/:-]+", value)
    return m.group(0) if m else None


def _merge_lists(base: list, patched: list, ours: list, path) -> list:
    base_by_key = {_element_key(x): x for x in base}
    patched_by_key = {_element_key(x): x for x in patched}
    if any(
        len(keys) != len(values)
        for keys, values in [(base_by_key, base), (patched_by_key, patched)]
    ):
        raise TomlConflict(f"{'.'.join(path)}: duplicate elements")
    ours_keys = {_element_key(x) for x in ours}
    added = [x for k, x in patched_by_key.items() if k not in base_by_key]
    # Elements that the patch removes, but that upstream changed.
    changed = {
        _element_name(x)
        for k, x in base_by_key.items()
        if k not in patched_by_key and k not in ours_keys
    } - {None}
    if changed & {_element_name(x) for x in added}:
        raise TomlConflict(f"{'.'.join(path)}: both changed {sorted(changed)}")

    ret = []
    for value in ours:
        key = _element_key(value)
        if key in base_by_key:
            if key not in patched_by_key:
                continue
            value = merge_values(
                base_by_key[key], patched_by_key[key], value, path + (key,)
            )
        elif _element_name(value) in changed:
            continue
        ret.append(value)
    return ret + [x for x in added if _element_key(x) not in ours_keys]


def merge_values(base: Any, patched: Any, ours: Any, path: tuple[str, ...] = ()) -> Any:
    """Apply the changes from base to patched to ours, for parsed TOML."""
    if patched == base or patched == ours:
        return ours
    if ours == base:
        return patched
    if all(isinstance(x, dict) for x in (base, patched, ours)):
        ret = {k: v for k, v in ours.items() if k in patched or k not in base}
        for key, value in patched.items():
            if key not in base:
                if ours.get(key, value) != value:
                    raise TomlConflict(f"{'.'.join(path + (key,))}: both added")
                ret[key] = value
            elif value != base[key] and key in ours:
                ret[key] = merge_values(base[key], value, ours[key], path + (key,))
        return ret
    if all(isinstance(x, list) for x in (base, patched, ours)):
        return _merge_lists(base, patched, ours, path)
    if (
        isinstance(patched, str)
        and isinstance(ours, str)
        and _is_cargo_requirement(path)
        and _requirements_overlap(patched, ours)
    ):
        return patched
    raise TomlConflict(
        f"{'.'.join(path)}: changed from {base!r} to {ours!r}, "
        f"and to {patched!r} in the patch"
    )


def _update_container(container, value) -> None:
    """Change a tomlkit container, leaving what is the same alone."""
    if isinstance(value, dict):
        for key in [k for k in container if k not in value]:
            del container[key]
        for key, new in value.items():
            if key in container and _same_kind(container[key], new):
                if container[key] != new:
                    _update_container(container[key], new)
            else:
                container[key] = new
        return
    keys = [_element_key(x) for x in value]
    for i in reversed(range(len(container))):
        if _element_key(container[i]) not in keys:
            del container[i]
    for i, new in enumerate(value):
        if i == len(container):
            container.append(new)
        elif container[i] != new:
            if _same_kind(container[i], new):
                _update_container(container[i], new)
            else:
                container[i] = new


def _same_kind(a, b) -> bool:
    return any(isinstance(a, kind) and isinstance(b, kind) for kind in (dict, list))


def merge_toml(base: bytes, patched: bytes, ours: bytes) -> bytes:
    """Apply the changes from base to patched to ours, for TOML documents.

    Raises:
      TomlConflict: if the changes conflict
    """
    import tomlkit
    from tomlkit.exceptions import TOMLKitError

    try:
        values = [tomllib.loads(x.decode()) for x in (base, patched, ours)]
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise TomlConflict(str(e)) from e
    merged = merge_values(*values)
    if merged == values[2]:
        return ours
    try:
        document = tomlkit.parse(ours.decode())
        _update_container(document, merged)
        text = document.as_string()
        written = tomllib.loads(text)
    except (TOMLKitError, tomllib.TOMLDecodeError) as e:
        raise TomlConflict(f"unable to edit: {e}") from e
    if written != merged:
        raise TomlConflict("unable to edit: the result differs")
    return text.encode()


def merge_file(path: str, base: bytes, patched: bytes, ours: bytes) -> bytes:
    """Apply the changes from base to patched to ours.

    Raises:
      PatchMergeConflict: if they conflict with the changes from base to ours
    """
    merge = Merge3(*[x.splitlines(True) for x in (base, ours, patched)])
    if not any(region[0] == "conflict" for region in merge.merge_regions()):
        return b"".join(merge.merge_lines())
    if not path.endswith(".toml"):
        raise PatchMergeConflict(path, "conflicting changes")
    try:
        return merge_toml(base, patched, ours)
    except TomlConflict as e:
        raise PatchMergeConflict(path, str(e)) from e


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
        read_old: Callable[[str], Optional[bytes]],
        patches: Iterator[tuple[str, bytes]],
    ):
        """Create a merger.

        Args:
          read_old: returns the contents of a file in the old source, without
            patches applied; None if there is no such file
          patches: names and contents of the patches for the old source, in order
        """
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
                merged = merge_file(path, base, patched, ours)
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
