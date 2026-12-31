#    merge_toml.py -- Porting patches to a new version of the source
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

"""Merge changes to TOML files by structure rather than by line."""

import tomllib
from typing import Any

import tomlkit
from merge3 import Merge3
from patiencediff import PatienceSequenceMatcher
from tomlkit.exceptions import TOMLKitError

from ...merge import PerFileMerger
from ...trace import mutter


class TomlConflict(Exception):
    """Two sets of changes to a TOML document conflict."""


class TomlFileMerger(PerFileMerger):
    """Merge TOML files that have conflicts when only looking at lines."""

    def file_matches(self, params):
        return params.base_path is not None and params.this_path.endswith(".toml")

    def merge_matching(self, params):
        sides = (params.base_lines, params.this_lines, params.other_lines)
        by_line = Merge3(*sides, sequence_matcher=PatienceSequenceMatcher)
        if not any(region[0] == "conflict" for region in by_line.merge_regions()):
            return "not_applicable", None
        try:
            merged = merge_toml(*[b"".join(lines) for lines in sides])
        except TomlConflict as e:
            mutter("unable to merge %s: %s", params.this_path, e)
            return "conflicted", list(
                by_line.merge_lines(
                    name_a=b"TREE",
                    name_b=b"MERGE-SOURCE",
                    start_marker=b"<<<<<<<",
                    mid_marker=b"=======",
                    end_marker=b">>>>>>>",
                )
            )
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            mutter("not merging %s by structure: %s", params.this_path, e)
            return "not_applicable", None
        return "success", merged.splitlines(True)


def merge_toml(base: bytes, this: bytes, other: bytes) -> bytes:
    """Apply the changes from base to other to this, keeping its formatting.

    Raises:
      TomlConflict: if the changes conflict
      tomllib.TOMLDecodeError: if one of the documents is not valid
    """
    values = [tomllib.loads(x.decode()) for x in (base, this, other)]
    merged = _merge_values(*values, ())
    if merged == values[1]:
        return this
    try:
        document = tomlkit.parse(this.decode())
        _update_container(document, merged)
        text = document.as_string()
        written = tomllib.loads(text)
    except (TOMLKitError, tomllib.TOMLDecodeError) as e:
        raise TomlConflict(f"unable to edit: {e}") from e
    if written != merged:
        raise TomlConflict("unable to edit: the result differs")
    return text.encode()


def _merge_values(base: Any, this: Any, other: Any, path: tuple[str, ...]) -> Any:
    if other in (base, this):
        return this
    if this == base:
        return other
    if all(isinstance(x, dict) for x in (base, this, other)):
        return _merge_tables(base, this, other, path)
    if all(isinstance(x, list) for x in (base, this, other)):
        return _merge_arrays(base, this, other, path)
    raise TomlConflict(
        f"{'.'.join(path)}: changed from {base!r} to {this!r} and {other!r}"
    )


def _merge_added(this: Any, other: Any, path: tuple[str, ...]) -> Any:
    """Merge a value that both sides added."""
    if isinstance(this, dict) and isinstance(other, dict):
        merged = _merge_tables({}, this, other, path)
        # Entries from different sides may not make sense together.
        if merged in (this, other):
            return merged
    elif this == other:
        return this
    raise TomlConflict(f"{'.'.join(path)}: both added")


def _merge_tables(base: dict, this: dict, other: dict, path: tuple[str, ...]) -> dict:
    ret = {}
    for key, value in this.items():
        key_path = path + (key,)
        if key not in base:
            ret[key] = _merge_added(value, other.get(key, value), key_path)
        elif key in other:
            ret[key] = _merge_values(base[key], value, other[key], key_path)
        else:
            left = _remove(base[key], value, key_path)
            if left:
                ret[key] = left
    for key, value in other.items():
        if key not in base and key not in this:
            ret[key] = value
        elif key not in this and _adds_entries(base[key], value):
            raise TomlConflict(f"{'.'.join(path + (key,))}: removed, but added to")
    return ret


def _is_collection(value: Any) -> bool:
    """Check for a table or array that only groups other tables."""
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, list) or not value:
        return False
    return all(isinstance(x, dict) for x in value)


def _adds_entries(base: Any, new: Any) -> bool:
    if isinstance(base, dict) and isinstance(new, dict):
        return any(key not in base for key in new)
    return _is_collection(base) and isinstance(new, list) and len(new) > len(base)


def _remove(base: Any, this: Any, path: tuple[str, ...]) -> Any:
    """Remove a value, returning what was added to it since base."""
    if _is_collection(base) and type(base) is type(this):
        return _merge_values(base, this, type(base)(), path)
    if _adds_entries(base, this):
        raise TomlConflict(f"{'.'.join(path)}: removed, but added to")
    return None


def _element_key(value: Any) -> str:
    if isinstance(value, dict):
        return repr([(k, value[k]) for k in ("name", "path") if k in value])
    return repr(value)


def _merge_arrays(base: list, this: list, other: list, path: tuple[str, ...]) -> list:
    sides = [{_element_key(x): x for x in side} for side in (base, this, other)]
    if any(len(keys) != len(side) for keys, side in zip(sides, (base, this, other))):
        raise TomlConflict(f"{'.'.join(path)}: duplicate elements")
    base_by_key, this_by_key, other_by_key = sides
    if (
        base_by_key.keys() - this_by_key.keys() - other_by_key.keys()
        and this_by_key.keys() - base_by_key.keys()
    ):
        # An element that is gone may also have been changed.
        raise TomlConflict(f"{'.'.join(path)}: both removed or changed elements")
    ret = []
    for key, value in this_by_key.items():
        if key in base_by_key:
            if key not in other_by_key:
                continue
            value = _merge_values(
                base_by_key[key], value, other_by_key[key], path + (key,)
            )
        elif other_by_key.get(key, value) != value:
            raise TomlConflict(f"{'.'.join(path + (key,))}: both added")
        ret.append(value)
    return ret + [
        value
        for key, value in other_by_key.items()
        if key not in base_by_key and key not in this_by_key
    ]


def _same_kind(a: Any, b: Any) -> bool:
    return any(isinstance(a, kind) and isinstance(b, kind) for kind in (dict, list))


def _update_container(container: Any, value: Any) -> None:
    """Change a tomlkit container, leaving what is the same alone."""
    if isinstance(value, dict):
        for key in [k for k in container if k not in value]:
            del container[key]
        for key, new in value.items():
            if key in container and _same_kind(container[key], new):
                if container[key] != new:
                    _update_container(container[key], new)
            elif key not in container or container[key] != new:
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
