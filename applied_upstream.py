#    applied_upstream.py -- Finding patches that upstream has applied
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

"""Finding patches that come from a commit that is in a new upstream release."""

import logging
import re
from functools import cached_property

from ...branch import Branch
from ...errors import InvalidRevisionId
from ...foreign import foreign_vcs_registry
from ...workingtree import WorkingTree
from .upstream import PackageVersionNotPresent
from .upstream.branch import UpstreamBranchSource

DIFF_START = re.compile(rb"^(diff |Index: |--- )", re.M)
# Other fields can mention a commit for other reasons, e.g. that it is reverted.
ORIGIN_FIELD = re.compile(
    rb"^(?:Origin|Applied-Upstream):(.*(?:\n[ \t]+\S.*)*)", re.M | re.I
)
COMMIT = re.compile(rb"(?:\bcommits?[:/ ]+|[?;&](?:id|h)=)([0-9a-f]{7,40})\b")


def origin_commits(patch: bytes) -> list[str]:
    """Return the commits that a patch comes from, according to its DEP-3 header."""
    header = DIFF_START.split(patch, maxsplit=1)[0]
    return [
        commit.decode()
        for field in ORIGIN_FIELD.findall(header)
        for commit in COMMIT.findall(field)
    ]


class AppliedUpstream:
    """Checks whether patches were applied upstream between two versions."""

    def __init__(
        self,
        tree: WorkingTree,
        upstream_branch: Branch,
        package: str,
        old_version: str,
        new_version: str,
    ):
        self._tree = tree
        self._upstream_branch = upstream_branch
        self._package = package
        self._versions = (old_version, new_version)

    @cached_property
    def _new_commits(self) -> list[str]:
        """The commits that are in the new version, but not in the old one."""
        source = UpstreamBranchSource.from_branch(
            self._upstream_branch, local_dir=self._tree.controldir
        )
        commits = []
        with source.upstream_branch.lock_read():
            try:
                old, new = (
                    source.version_as_revisions(self._package, version)[None][0]
                    for version in self._versions
                )
            except PackageVersionNotPresent as e:
                logging.info("Unable to check for commits in upstream: %s", e)
                return []
            graph = source.upstream_branch.repository.get_graph()
            for revid in graph.find_unique_ancestors(new, [old]):
                try:
                    foreign_revid, _ = foreign_vcs_registry.parse_revision_id(revid)
                except InvalidRevisionId:
                    continue
                if isinstance(foreign_revid, bytes):
                    commits.append(foreign_revid.decode())
        return commits

    def __call__(self, patch: bytes) -> bool:
        """Check whether all commits that a patch comes from are new."""
        commits = origin_commits(patch)
        return bool(commits) and all(
            any(new.startswith(commit) for new in self._new_commits)
            for commit in commits
        )
