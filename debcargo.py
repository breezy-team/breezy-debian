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
import os
import shutil
import subprocess
import tempfile
import tomllib
from typing import Iterable, NamedTuple, Optional
from urllib.request import urlopen

from debian.changelog import Version
from debmutate.changelog import ChangelogEditor
from debmutate.debcargo import parse_debcargo_source_name

from breezy.plugins.quilt.wrapper import (
    QuiltError,
    quilt_delete,
    quilt_unapplied,
    run_quilt,
)

from ...errors import BzrError
from ...workingtree import WorkingTree
from .quilt_refresh import QuiltPatchDoesNotApply
from .source_distiller import DebcargoError, cargo_translate_dashes
from .util import find_changelog

INDEX_URL = "https://index.crates.io/"

PATCHES_DIR = "debian/patches"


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


def crate_versions(crate: str) -> list[str]:
    """Return the versions of a crate that haven't been yanked."""
    with urlopen(INDEX_URL + index_path(crate)) as f:
        entries = [json.loads(line) for line in f]
    return [entry["vers"] for entry in entries if not entry["yanked"]]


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


def refresh_patches(patches_path: str, source_dir: str) -> list[str]:
    """Refresh patches that only apply with fuzz, which dpkg-source refuses.

    Args:
      patches_path: Directory with the patches; only changed if all is well
      source_dir: Directory with the unpacked crate
    Returns: names of the patches that were dropped, since they are upstream
    Raises:
      QuiltPatchDoesNotApply: if one of the patches doesn't apply
    """
    new_patches_path = os.path.join(source_dir, PATCHES_DIR)
    shutil.copytree(patches_path, new_patches_path)
    dropped = []
    refreshed = []
    for name in quilt_unapplied(source_dir, PATCHES_DIR):
        try:
            run_quilt(
                ["push", "--fuzz=0", name],
                working_dir=source_dir,
                patches_dir=PATCHES_DIR,
            )
            continue
        except QuiltError as e:
            if e.stdout.rstrip().endswith("can be reverse-applied"):
                quilt_delete(source_dir, name, PATCHES_DIR, remove=True)
                dropped.append(name)
                continue
        try:
            run_quilt(["push", name], working_dir=source_dir, patches_dir=PATCHES_DIR)
        except QuiltError as e:
            raise QuiltPatchDoesNotApply(name, e) from e
        run_quilt(
            ["refresh", "-p", "ab", "--no-index"],
            working_dir=source_dir,
            patches_dir=PATCHES_DIR,
        )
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
    return dropped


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

    new_version = newest_version(crate_versions(crate), semver)
    if new_version is None or Version(mangle_version(new_version)) <= Version(
        old_version
    ):
        raise NoNewCrateVersion(crate, old_version)

    dropped: list[str] = []
    patches_path = tree.abspath(os.path.join(debian_path, "patches"))
    with tempfile.TemporaryDirectory() as td:
        if os.path.exists(os.path.join(patches_path, "series")):
            source_dir = os.path.join(td, "source")
            run_debcargo(
                "extract", tree.abspath(config_path), source_dir, crate, new_version
            )
            dropped = refresh_patches(patches_path, source_dir)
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
            entry.version = Version(f"{mangle_version(new_version)}-{debian_revision}")
        for name in dropped:
            editor.add_entry([f"Drop patch {name}, present upstream."])
    tree.smart_add([tree.abspath(debian_path)])
    tree.commit(
        f"{crate}: New upstream release {new_version}.",
        specific_files=[debian_path],
        committer=committer,
    )
    return CrateUpdate(crate, old_version, mangle_version(new_version))
