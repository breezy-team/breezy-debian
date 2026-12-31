#    debcargo.py -- Updating of packages that use debcargo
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

"""Updating of packages that use debcargo.

The packaging branch only has the overlay for these; debcargo combines it with
the crate when building the source package.
"""

import json
import logging
import os
import shutil
import re
import subprocess
import tempfile
import tomllib
from typing import Any, Iterable, Iterator, NamedTuple, Optional
from urllib.request import urlopen

import tomlkit
from debian.changelog import Version
from debmutate.changelog import ChangelogEditor
from debmutate.debcargo import (
    debcargo_version_to_semver,
    parse_debcargo_source_name,
)
from semantic_version import NpmSpec
from semantic_version import Version as CrateVersion

from ...errors import BzrError
from ...workingtree import WorkingTree
from .apt_repo import Apt, LocalApt
from .patch_merge import Entries, PatchMergeConflict, PatchMerger
from .quilt_refresh import old_patches, refresh_patches
from .source_distiller import DebcargoError, cargo_translate_dashes
from .util import find_changelog

INDEX_URL = "https://index.crates.io/"

# Where debcargo writes patches, e.g. to remove features.
GENERATED_PATCHES = "auto/"


class DebcargoUnsupported(BzrError):
    _fmt = "Unable to update debcargo package: %(reason)s"

    def __init__(self, reason: str):
        super().__init__(reason=reason)


class NoNewCrateVersion(BzrError):
    _fmt = "There is no newer version of %(crate)s than %(version)s."

    def __init__(self, crate: str, version: str):
        super().__init__(crate=crate, version=version)


class CrateUpdate(NamedTuple):
    crate: str
    old_version: str
    new_version: str


def mangle_version(version: str) -> str:
    """Convert a crate version to an upstream version the way debcargo does."""
    return version.split("+", 1)[0].replace("-", "~")


def index_path(crate: str) -> str:
    """Return the path of a crate in the crates.io index."""
    name = crate.lower()
    if len(name) <= 2:
        return f"{len(name)}/{name}"
    if len(name) == 3:
        return f"3/{name[0]}/{name}"
    return f"{name[:2]}/{name[2:4]}/{name}"


def crate_versions(crate: str) -> dict[str, bool]:
    """Return the versions of a crate, and whether they have been yanked."""
    with urlopen(INDEX_URL + index_path(crate)) as f:
        entries = [json.loads(line) for line in f]
    return {entry["vers"]: entry["yanked"] for entry in entries}


def find_crate_version(versions: Iterable[str], upstream_version: str) -> Optional[str]:
    """Find the crate version that an upstream version was made from."""
    # debcargo adds a suffix like +ds if it leaves out files.
    mangled = upstream_version.split("+", 1)[0]
    return next((v for v in versions if mangle_version(v) == mangled), None)


def newest_version(versions: Iterable[str], semver: Optional[str]) -> Optional[str]:
    """Find the newest stable version.

    Args:
      versions: Crate versions
      semver: Only consider versions that start with this, e.g. "0.4"
    """
    candidates = [
        v
        for v in versions
        if "-" not in v.split("+", 1)[0]
        and (semver is None or v.startswith(semver + "."))
    ]
    return max(candidates, key=lambda v: Version(mangle_version(v)), default=None)


def run_debcargo(
    command: str, config_path: str, directory: str, crate: str, version: str
) -> None:
    try:
        subprocess.check_call(
            [
                "debcargo",
                command,
                "--config",
                config_path,
                "--directory",
                directory,
                crate,
                version,
            ],
            # debcargo unpacks here and then moves the result.
            cwd=os.path.dirname(directory),
        )
    except subprocess.CalledProcessError as e:
        raise DebcargoError() from e


def regenerate_patches(
    debian_path: str, patches_path: str, crate: str, version: str
) -> None:
    """Create a copy of the patches, with those that debcargo generates updated.

    Args:
      debian_path: Path to the packaging, which isn't changed
      patches_path: Directory to create
      crate: Name of the crate
      version: Version of the crate to generate patches for
    """
    with tempfile.TemporaryDirectory() as td:
        overlay_path = os.path.join(td, "debian")
        shutil.copytree(debian_path, overlay_path)
        output_path = os.path.join(td, "package")
        try:
            run_debcargo(
                "package",
                os.path.join(overlay_path, "debcargo.toml"),
                output_path,
                crate,
                version,
            )
        except DebcargoError:
            # Expected if other patches no longer apply. debcargo then leaves the
            # new patches in the output, if it generated any.
            logging.info("Patches of %s need to be refreshed.", crate)
        new_patches_path = os.path.join(output_path, "debian", "patches")
        if os.path.exists(new_patches_path):
            shutil.copytree(new_patches_path, patches_path)
            return
    shutil.copytree(
        os.path.join(debian_path, "patches"),
        patches_path,
        ignore=shutil.ignore_patterns("auto"),
    )
    series_path = os.path.join(patches_path, "series")
    with open(series_path) as f:
        lines = [line for line in f if not line.startswith(GENERATED_PATCHES)]
    with open(series_path, "w") as f:
        f.writelines(lines)


def iter_dependencies(manifest: dict[str, Any]) -> Iterator[tuple[Any, dict]]:
    """Find the dependencies in a Cargo.toml that have a version.

    Returns: iterator over keys and tables that have the version under "version"
    """
    for prefix, section in [("", manifest), *manifest.get("target", {}).items()]:
        for kind in ("dependencies", "dev-dependencies", "build-dependencies"):
            for name, dependency in section.get(kind, {}).items():
                # Published crates always use a table.
                if isinstance(dependency, dict) and "version" in dependency:
                    yield (prefix, kind, name), dependency


def is_available(apt: Apt, crate: str, requirement: str) -> bool:
    """Check whether the archive has a version of a crate that is accepted."""
    spec = NpmSpec(
        " ".join(
            # Without an operator, Cargo accepts all compatible versions.
            "^" + part if part[0].isdigit() and "*" not in part else part
            for part in requirement.replace(" ", "").split(",")
        )
    )
    # Older versions can be in packages like librust-rand-0.8-dev.
    suffixes = {""}
    for major, minor in re.findall(r"(?<![\d.])(\d+)(?:\.(\d+))?", requirement):
        suffixes.add(f"-{major}" if major != "0" else f"-0.{minor or 0}")
    name = crate.replace("_", "-").lower()
    return any(
        CrateVersion(
            debcargo_version_to_semver(Version(binary["Version"]).upstream_version)
        )
        in spec
        for suffix in suffixes
        for binary in apt.iter_binary_by_name(f"librust-{name}{suffix}-dev")
    )


def _without_versions(contents: bytes) -> dict[str, Any]:
    manifest = tomllib.loads(contents.decode())
    for _, dependency in iter_dependencies(manifest):
        del dependency["version"]
    return manifest


def choose_versions(
    apt: Apt, base: bytes, patched: bytes, new: bytes, only_file: bool
) -> tuple[bytes, bytes]:
    """Decide on versions of dependencies that both a patch and upstream changed.

    A patch for a dependency isn't needed if the archive has a version that upstream
    now supports. It still is if the archive only has the version from the patch.

    Args:
      apt: archive that the package is going to be built with
      base: Cargo.toml in the old version
      patched: Cargo.toml in the old version, with the patch applied
      new: Cargo.toml in the new version
      only_file: whether the patch doesn't change any other files
    Returns: base and patched, updated so that the chosen versions don't conflict
    """
    base_doc, patched_doc = (tomlkit.parse(x.decode()) for x in (base, patched))
    base_deps, patched_deps = (
        dict(iter_dependencies(d)) for d in (base_doc, patched_doc)
    )
    new_deps = dict(iter_dependencies(tomllib.loads(new.decode())))
    # Changes to the code or features may depend on the version in the patch.
    only_versions = only_file and _without_versions(base) == _without_versions(patched)
    for key in base_deps.keys() & patched_deps.keys() & new_deps.keys():
        old, wanted, upstream = (
            str(deps[key]["version"]) for deps in (base_deps, patched_deps, new_deps)
        )
        if old in (wanted, upstream):
            continue
        crate = new_deps[key].get("package", key[-1])
        if wanted == upstream:
            base_deps[key]["version"] = upstream
        elif is_available(apt, crate, upstream):
            if only_versions:
                patched_deps[key]["version"] = old
        elif is_available(apt, crate, wanted):
            base_deps[key]["version"] = upstream
    return base_doc.as_string().encode(), patched_doc.as_string().encode()


class CratePatchMerger(PatchMerger):
    """Ports patches for crates, using the versions of dependencies in the archive."""

    def _merge(self, base: Entries, patched: Entries, new: Entries) -> bytes:
        path = "Cargo.toml"
        sides = [entries.get(path) for entries in (base, patched, new)]
        if None not in sides and len(set(sides)) == 3:
            assert self._sources is not None
            changed = {p for p in base | patched if base.get(p) != patched.get(p)}
            with LocalApt() as apt:
                chosen = choose_versions(
                    apt,
                    *(self._sources.get_blob(sha) for _, sha in sides),
                    only_file=changed == {path},
                )
            for entries, contents in zip((base, patched), chosen):
                entries[path] = (entries[path][0], self._sources.add_blob(contents))
        return super()._merge(base, patched, new)


def update_crate(
    tree: WorkingTree,
    subpath: str = "",
    committer: Optional[str] = None,
    debian_revision: Optional[str] = None,
) -> CrateUpdate:
    """Update a package that uses debcargo to the newest version of the crate."""
    debian_path = os.path.join(subpath, "debian")
    config_path = os.path.join(debian_path, "debcargo.toml")
    config = tomllib.loads(tree.get_file_text(config_path).decode())
    if "crate_src_path" in config:
        raise DebcargoUnsupported("the crate does not come from crates.io")
    if config.get("overlay") != "." or not config.get("overlay_write_back", True):
        raise DebcargoUnsupported("debcargo does not write to the packaging")

    changelog, _ = find_changelog(tree, subpath, merge=False, max_blocks=1)
    old_version = changelog.version.upstream_version
    crate, semver = parse_debcargo_source_name(
        changelog.package, config.get("semver_suffix", False)
    )
    if "-" in crate:
        crate = cargo_translate_dashes(crate)

    versions = crate_versions(crate)
    new_version = newest_version(
        [version for version, yanked in versions.items() if not yanked], semver
    )
    if new_version is None or Version(mangle_version(new_version)) <= Version(
        old_version
    ):
        raise NoNewCrateVersion(crate, old_version)

    changes: dict[str, str] = {}
    patches_path = tree.abspath(os.path.join(debian_path, "patches"))
    with tempfile.TemporaryDirectory() as td:
        if os.path.exists(os.path.join(patches_path, "series")):
            source_dir = os.path.join(td, "source")
            run_debcargo(
                "extract", tree.abspath(config_path), source_dir, crate, new_version
            )
            old_crate_version = find_crate_version(versions, old_version)

            def unpack_old(directory: str) -> None:
                if old_crate_version is None:
                    raise PatchMergeConflict(
                        None, f"{crate} {old_version} is not on crates.io"
                    )
                run_debcargo(
                    "extract",
                    tree.abspath(config_path),
                    directory,
                    crate,
                    old_crate_version,
                )

            new_patches_path = os.path.join(td, "patches")
            regenerate_patches(
                tree.abspath(debian_path), new_patches_path, crate, new_version
            )
            with CratePatchMerger(unpack_old, old_patches(tree, subpath)) as merger:
                changes = refresh_patches(new_patches_path, source_dir, merger)
            shutil.rmtree(patches_path)
            if os.path.exists(new_patches_path):
                shutil.copytree(new_patches_path, patches_path)
        # This adds a changelog entry and updates the other generated files.
        run_debcargo(
            "package",
            tree.abspath(config_path),
            os.path.join(td, "package"),
            crate,
            new_version,
        )

    with ChangelogEditor(
        tree.abspath(os.path.join(debian_path, "changelog"))
    ) as editor:
        entry = editor[0]
        # Rather than UNRELEASED-FIXME-AUTOGENERATED-DEBCARGO.
        entry.distributions = "UNRELEASED"
        if debian_revision is not None:
            entry.version = Version(
                f"{entry.version.upstream_version}-{debian_revision}"
            )
        for line in changes.values():
            editor.add_entry([line])
    tree.smart_add([tree.abspath(debian_path)])
    tree.commit(
        f"{crate}: New upstream release {new_version}.",
        specific_files=[debian_path],
        committer=committer,
    )
    return CrateUpdate(crate, old_version, mangle_version(new_version))
