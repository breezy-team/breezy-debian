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
from typing import Optional
from urllib.parse import urlsplit

from ... import urlutils
from ...branch import Branch
from ...errors import InvalidRevisionId
from ...foreign import foreign_vcs_registry
from ...workingtree import WorkingTree
from .upstream import PackageVersionNotPresent
from .upstream.branch import UpstreamBranchSource

DIFF_START = re.compile(rb"^(diff |Index: |--- )", re.M)
FIELD = re.compile(
    rb"^(Origin|Applied-Upstream|Forwarded):(.*(?:\n[ \t]+\S.*)*)", re.M | re.I
)
COMMIT = re.compile(rb"(?:\bcommits?[:/ ]+|[?;&](?:id|h)=)([0-9a-f]{7,40})\b")
PULL_REQUEST = re.compile(
    rb"(\w+://[^\s,]+?)/(?:-/)?(?:pull|pulls|merge_requests)/([0-9]+)\b"
)
# What GitHub, Forgejo and GitLab put in the messages of commits.
MERGED_PULL_REQUEST = re.compile(
    r"\AMerge pull request #(\d+) from "
    r"|\AMerge pull request '.*' \(#(\d+)\)"
    r"|\A.*\(#(\d+)\)$"
    r"|^See merge request \S*!(\d+)$",
    re.M,
)


def _fields(patch: bytes, *names: bytes) -> list[bytes]:
    """Return the values of fields in the DEP-3 header of a patch."""
    header = DIFF_START.split(patch, maxsplit=1)[0]
    return [value for name, value in FIELD.findall(header) if name.lower() in names]


def origin_commits(patch: bytes) -> list[str]:
    """Return the commits that a patch comes from."""
    # Other fields can mention a commit for other reasons, e.g. that it is reverted.
    return [
        commit.decode()
        for field in _fields(patch, b"origin", b"applied-upstream")
        for commit in COMMIT.findall(field)
    ]


def _repository(url: str) -> tuple[str, str]:
    """Return what identifies a repository, regardless of how it is accessed."""
    parts = urlsplit(url)
    return parts.hostname or "", parts.path.strip("/").removesuffix(".git").lower()


def pull_requests(patch: bytes, upstream_url: str) -> list[int]:
    """Return the pull requests for an upstream repository that a patch is from."""
    return [
        int(number)
        for field in _fields(patch, b"origin", b"applied-upstream", b"forwarded")
        for url, number in PULL_REQUEST.findall(field)
        if _repository(url.decode()) == _repository(upstream_url)
    ]


def merged_pull_request(message: str) -> Optional[int]:
    """Return the pull request that a commit merges, according to its message."""
    m = MERGED_PULL_REQUEST.search(message)
    return None if m is None else int(m[m.lastindex or 0])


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
    def _source(self) -> UpstreamBranchSource:
        return UpstreamBranchSource.from_branch(
            self._upstream_branch, local_dir=self._tree.controldir
        )

    @cached_property
    def _new_revisions(self) -> set[bytes]:
        """The revisions that are in the new version, but not in the old one."""
        with self._source.upstream_branch.lock_read():
            try:
                old, new = (
                    self._source.version_as_revisions(self._package, version)[None][0]
                    for version in self._versions
                )
            except PackageVersionNotPresent as e:
                logging.info("Unable to check for commits in upstream: %s", e)
                return set()
            graph = self._source.upstream_branch.repository.get_graph()
            return graph.find_unique_ancestors(new, [old])

    @cached_property
    def _new_commits(self) -> list[str]:
        commits = []
        for revid in self._new_revisions:
            try:
                foreign_revid, _ = foreign_vcs_registry.parse_revision_id(revid)
            except InvalidRevisionId:
                continue
            if isinstance(foreign_revid, bytes):
                commits.append(foreign_revid.decode())
        return commits

    @cached_property
    def _new_pull_requests(self) -> set[Optional[int]]:
        repository = self._source.upstream_branch.repository
        with repository.lock_read():
            return {
                merged_pull_request(revision.message)
                for _, revision in repository.iter_revisions(self._new_revisions)
                if revision is not None
            }

    def _has_commit(self, commit: str) -> bool:
        return any(new.startswith(commit) for new in self._new_commits)

    def __call__(self, patch: bytes) -> bool:
        """Check whether all commits or pull requests that a patch is from are new."""
        commits = origin_commits(patch)
        if commits and all(self._has_commit(commit) for commit in commits):
            return True
        requests = pull_requests(
            patch, urlutils.strip_segment_parameters(self._upstream_branch.user_url)
        )
        return bool(requests) and self._new_pull_requests.issuperset(requests)
