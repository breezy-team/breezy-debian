#    upstream.py -- Providers of upstream source
#    Copyright (C) 2009 Canonical Ltd.
#    Copyright (C) 2009-2020 Jelmer Vernooij <jelmer@debian.org>
#
#    This file is part of brz-debian.
#
#    brz-debian is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    brz-debian is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with brz-debian; if not, write to the Free Software
#    Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA

import os
import re
import subprocess
import shutil
import sys
import tempfile

from debmutate.versions import strip_dfsg_suffix
from debmutate.watch import WatchEditor, parse_watch_file

from ....errors import BzrError
from ....transport import NoSuchFile
from .... import osutils
from ....trace import note, warning
from . import UpstreamSource, PackageVersionNotPresent
from ..util import export_with_nested


class UScanError(BzrError):
    _fmt = "UScan failed to run: %(errors)s."

    def __init__(self, errors):
        self.errors = errors


class NoWatchFile(BzrError):
    _fmt = "Tree %(tree)r has no watch file %(path)s."

    def __init__(self, tree, path):
        BzrError.__init__(self, tree=tree, path=path)


class WatchLineWithoutMatches(BzrError):
    _fmt = "No matching files for watch line %(line)r."

    def __init__(self, line):
        BzrError.__init__(self, line=line)


class WatchLineWithoutMatchingHrefs(PackageVersionNotPresent):
    _fmt = (
        "No match for %(mangled_version)s was not found for %(line)r in %(upstream)s."
    )

    def __init__(self, mangled_version, line, package, version, upstream):
        BzrError.__init__(
            self,
            package=package,
            version=version,
            upstream=upstream,
            mangled_version=mangled_version,
            line=line,
        )


PRERELEASE_PATTERN = r"[0-9][-._~]?(?:alpha|beta|rc|pre|preview|dev)[-.]?[0-9]*$"
PRERELEASE_PREFIX = "0~prerelease~"


def _sort_prereleases_first(path):
    """Change a watch file so that uscan prefers any release to a pre-release."""
    rule = f"s/^(.*{PRERELEASE_PATTERN})/{PRERELEASE_PREFIX}$1/"
    with WatchEditor(path=path, allow_reformatting=True) as updater:
        for entry in updater.watch_file.entries:
            try:
                existing = entry.get_option("uversionmangle")
            except KeyError:
                existing = None
            # uscan doesn't support combining "auto" with other rules, and all it
            # does is change how pre-releases are written.
            if existing in (None, "auto"):
                entry.set_option("uversionmangle", rule)
            else:
                entry.set_option("uversionmangle", f"{existing};{rule}")


# Where uscan looks for keys, relative to the debian directory.
SIGNING_KEYS = [
    "upstream/signing-key.asc",
    "upstream/signing-key.pgp",
    "upstream-signing-key.pgp",
]


class UScanSource(UpstreamSource):
    """Upstream source that uses uscan."""

    def __init__(
        self,
        tree,
        subpath=None,
        top_level=False,
        auto_fix=False,
        skip_signatures: bool = False,
    ):
        self.tree = tree
        self.subpath = subpath
        self.top_level = top_level
        self.auto_fix = auto_fix
        self.skip_signatures = skip_signatures

    def __repr__(self):
        return (
            "<%s(%r, subpath=%r, top_level=%r, auto_fix=%r,skip_signatures=%r)>"
        ) % (
            type(self).__name__,
            self.tree,
            self.subpath,
            self.top_level,
            self.auto_fix,
            self.skip_signatures,
        )

    @classmethod
    def from_tree(
        cls,
        tree,
        subpath: str,
        top_level: bool = False,
        auto_fix: bool = False,
        skip_signatures: bool = False,
    ):
        if top_level:
            file = "watch"
        else:
            file = "debian/watch"
        if subpath:
            file = osutils.pathjoin(subpath, file)
        if not tree.has_filename(file):
            raise NoWatchFile(tree, file)
        return cls(
            tree,
            subpath=subpath,
            top_level=top_level,
            auto_fix=auto_fix,
            skip_signatures=skip_signatures,
        )

    def _export_file(self, name, directory):
        if self.top_level:
            file = name
        else:
            file = "debian/" + name
        if self.subpath:
            file = osutils.pathjoin(self.subpath, file)
        if not self.tree.has_filename(file):
            raise NoSuchFile(file, self.tree)
        output_path = os.path.join(directory, "debian", name)
        output_dir = os.path.dirname(output_path)
        if not os.path.isdir(output_dir):
            os.makedirs(output_dir)
        with open(output_path, "wb") as f:
            f.write(self.tree.get_file_text(file))
        if self.auto_fix:
            self._do_auto_fix(output_path)
        return output_path

    @staticmethod
    def _do_auto_fix(path):
        try:
            from lintian_brush.watch import fix_watch_issues
        except ModuleNotFoundError:
            warning(
                "Not auto-fixing debian/watch file, "
                "since lintian-brush is not installed."
            )
        else:
            with WatchEditor(path=path, allow_reformatting=True) as updater:
                fix_watch_issues(updater)

    def get_latest_version(self, package, current_version):
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                watch_tempfilename = self._export_file("watch", tmpdir)
            except NoSuchFile:
                note("No watch file to use to check latest upstream release.")
                return None, None
            args = [
                "--watchfile=%s" % watch_tempfilename,
                "--package=%s" % package,
                "--report",
                "--no-download",
                "--upstream-version=%s" % current_version,
            ]
            if self.skip_signatures:
                args.append("--skip-signature")
            with open(watch_tempfilename) as f:
                wf = parse_watch_file(f)
            old_version = strip_dfsg_suffix(str(current_version))
            if wf and not re.search(PRERELEASE_PATTERN, old_version):
                _sort_prereleases_first(watch_tempfilename)
            text, retcode = _run_dehs_uscan(args, cwd=tmpdir)
        # This has uversionmangle applied.
        new_version = _xml_report_extract_upstream_version(text)
        if new_version is None:
            for w in _xml_report_extract_warnings(text):
                if re.match(
                    "In (.*)/watch no matching files for watch line", w.splitlines()[0]
                ):
                    raise WatchLineWithoutMatches(w.splitlines()[1])
                raise UScanError(w)
            return None, None
        if new_version.startswith(PRERELEASE_PREFIX):
            note("There are only pre-releases upstream.")
            return None, None
        return new_version, new_version

    def get_recent_versions(self, package, since_version=None):
        raise NotImplementedError(self.get_recent_versions)

    def has_signing_key(self):
        """Check whether the package comes with keys to verify releases with."""
        directory = self.subpath or ""
        if not self.top_level:
            directory = osutils.pathjoin(directory, "debian")
        return any(
            self.tree.has_filename(osutils.pathjoin(directory, name))
            for name in SIGNING_KEYS
        )

    def fetch_tarballs(self, package, version, target_dir, components=None):
        note("Using uscan to look for the upstream tarball.")
        with tempfile.TemporaryDirectory() as tmpdir:
            container = os.path.join(tmpdir, "container")
            os.mkdir(container)
            if self.top_level:
                subdir = ""
            else:
                subdir = "debian"
            if self.subpath:
                subdir = osutils.pathjoin(self.subpath, subdir)
            # Just export all of debian/, since e.g. uupdate needs more of it.
            export_with_nested(
                self.tree,
                os.path.join(container, "debian"),
                format="dir",
                subdir=subdir,
            )
            # Files used for ctype=node and ctype=perl
            for name in ["package.json", "META.json"]:
                try:
                    text = self.tree.get_file_text(name)
                except NoSuchFile:
                    pass
                else:
                    with open(os.path.join(container, name), "wb") as f:
                        f.write(text)
            if self.auto_fix:
                self._do_auto_fix(os.path.join(container, "debian", "watch"))
            args = [
                "--force-download",
                "--rename",
                "--check-dirname-level=0",
                "--download",
                # In the current directory, uscan removes git repositories
                # before verifying the signature of the tag.
                "--destdir=%s" % tmpdir,
            ]
            if self.skip_signatures:
                args.append("--skip-signature")
            # The suffix can be ours, rather than something that debian/watch
            # knows about.
            for debversion in dict.fromkeys([version, strip_dfsg_suffix(version)]):
                # uscan drops the Debian revision, or whatever looks like one.
                text, r = _run_dehs_uscan(
                    args + ["--download-debversion=%s-1" % debversion], cwd=container
                )
                _xml_report_extract_errors(text)
                orig_files = _xml_report_extract_target_paths(text)
                if orig_files:
                    break
            else:
                # It can't look up the versions of groups, or all mangled ones.
                newest, r = _run_dehs_uscan(args, cwd=container)
                paths = _xml_report_extract_target_paths(newest)
                if _tarball_versions(package, paths) == {_strip_dfsg_suffixes(version)}:
                    _xml_report_extract_errors(newest)
                    text, orig_files = newest, paths
            if not orig_files:
                for w in _xml_report_extract_warnings(text):
                    m = re.match(
                        "In (.*) no matching (?:hrefs|files) for version (.*) in watch line",
                        w.splitlines()[0],
                    )
                    if m:
                        # Newer versions of uscan don't include the line itself.
                        raise WatchLineWithoutMatchingHrefs(
                            m.group(2), w.splitlines()[-1], package, version, self
                        )
                    raise UScanError(w)
                raise PackageVersionNotPresent(package, version, self)
            _xml_report_print_warnings(text)
            if all([os.path.exists(p) for p in orig_files]):
                pass
            else:
                orig_files = [
                    entry.path
                    for entry in os.scandir(tmpdir)
                    if entry.name != "container"
                ]
                if not orig_files:
                    note("uscan could not find the needed tarballs.")
                    raise PackageVersionNotPresent(package, version, self)
            ret = []
            for src in orig_files:
                # The name has the version that uscan found, without our suffix.
                name = re.sub(
                    r"^%s_.*?(?=\.orig[-.])" % re.escape(package),
                    lambda m: f"{package}_{version}",
                    os.path.basename(src),
                )
                dst = os.path.join(target_dir, name)
                ret.append(dst)
                shutil.copy(os.path.join(tmpdir, src), dst)

            return [src for src in ret if not src.endswith(".asc")]


def _xml_report_extract_upstream_version(text):
    _xml_report_extract_errors(text)
    from xml.sax.saxutils import unescape

    # uscan --dehs's output isn't well-formed XML, so let's fall back to
    # regexes instead..
    # The version is empty if there is no usable release.
    um = re.search(b"<upstream-version>(.+)</upstream-version>", text)
    if um:
        return unescape(um.group(1).decode())
    return None


def _xml_report_extract_target_paths(text):
    from xml.sax.saxutils import unescape

    return [
        unescape(m.group(1).decode())
        for m in re.finditer(rb"<(?:component-)?target-path>(.*)</", text)
    ]


def _strip_dfsg_suffixes(version):
    # In a group, the main version has a suffix of its own.
    return re.sub(r"[+~](dfsg|ds)[0-9.]*(?=[+~]|$)", "", version)


def _tarball_versions(package, paths):
    """Return the upstream versions, without DFSG suffixes, of some tarballs."""
    pattern = re.compile(re.escape(package) + r"_(.*)\.orig(-[^.]*)?\.tar\.[a-z0-9]+")
    matches = [pattern.fullmatch(os.path.basename(path)) for path in paths]
    return {_strip_dfsg_suffixes(m.group(1)) for m in matches if m}


def _run_dehs_uscan(args, cwd):
    p = subprocess.Popen(
        ["uscan", "--dehs"] + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
    )
    (stdout, stderr) = p.communicate()
    if b"</dehs>" not in stdout:
        error = stderr.decode()
        lines = [
            line for line in error.splitlines() if not line.startswith("uscan warn: ")
        ]
        for line in lines:
            m = re.match("uscan (?:error|die):? (.*)", line)
            if m:
                raise UScanError(m.group(1))
        raise UScanError("\n".join(lines) or error)
    sys.stderr.write(stderr.decode())
    return stdout, p.returncode


def _xml_report_extract_warnings(text):
    from xml.sax.saxutils import unescape

    for m in re.finditer(b"<warnings>(.*?)</warnings>", text, flags=(re.M | re.S)):
        yield unescape(m.group(1).decode())


def _xml_report_print_warnings(text):
    for w in _xml_report_extract_warnings(text):
        warning(w)


def _xml_report_extract_errors(text):
    from xml.sax.saxutils import unescape

    lines = [
        unescape(m.group(1).decode())
        for m in re.finditer(b"<errors>(.*?)</errors>", text, flags=(re.M | re.S))
    ]
    ignored = []
    for line in lines:
        if not line.startswith("uscan warn: "):
            raise UScanError(line)
        else:
            ignored.append(line[len("uscan warn: ") :])

    for line in lines:
        raise UScanError(line)

    return ignored


class UScanOrBranchSource(UpstreamSource):
    """Upstream source that uses a branch when the watch file doesn't work."""

    def __init__(self, uscan_source, branch_source):
        self._uscan_source = uscan_source
        self._branch_source = branch_source

    def __repr__(self):
        return f"{type(self).__name__}({self._uscan_source!r}, {self._branch_source!r})"

    def fetch_tarballs(self, package, version, target_dir, components=None):
        try:
            return self._uscan_source.fetch_tarballs(
                package, version, target_dir, components
            )
        except (PackageVersionNotPresent, UScanError) as e:
            # The release could have an invalid signature.
            if self._uscan_source.has_signing_key():
                raise
            warning("Using the upstream branch, since uscan failed: %s", e)
            try:
                return self._branch_source.fetch_tarballs(
                    package, version, target_dir, components
                )
            except PackageVersionNotPresent:
                raise e
