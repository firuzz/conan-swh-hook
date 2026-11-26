import inspect
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from conan.errors import ConanException
from conan.internal.errors import NotFoundException
from conan.tools import files


_API = "https://archive.softwareheritage.org/api/1/"
_GET = files.get
_GET_SIGNATURE = inspect.signature(_GET)
_ID = re.compile(r"^[0-9a-f]{40}$")
_ARCHIVE = re.compile(
    r"^/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+)/archive/refs/tags/"
    r"([A-Za-z0-9._/-]+)\.tar\.gz$"
)


def _github_tag(url):
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() != "github.com" or parts.query or parts.fragment:
        return None
    match = _ARCHIVE.fullmatch(parts.path)
    if not match:
        return None
    owner, repository, tag = match.groups()
    return f"https://github.com/{owner}/{repository}", tag


def _request(path, method="GET"):
    request = Request(_API + path, method=method, headers={"Accept": "application/json",
                                                           "User-Agent": "conan-swh-fallback"})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ConanException("Software Heritage returned an invalid object identifier")
    return value


def _directory_for_tag(origin, tag):
    visit = _request(f"origin/{origin}/visit/latest/?visit_type=git&require_snapshot=true")
    snapshot = _identifier(visit.get("snapshot"))
    branch = f"refs/tags/{tag}"
    query = urlencode({"branches_from": branch, "branches_count": 1})
    snapshot_data = _request(f"snapshot/{snapshot}/?{query}")
    target = snapshot_data.get("branches", {}).get(branch)
    if not isinstance(target, dict):
        raise ConanException(f"Software Heritage snapshot does not contain tag {branch}")

    for _ in range(10):
        kind = target.get("target_type")
        object_id = _identifier(target.get("target"))
        if kind == "directory":
            return object_id
        if kind == "revision":
            return _identifier(_request(f"revision/{object_id}/").get("directory"))
        if kind != "release":
            raise ConanException(f"Unsupported Software Heritage tag target: {kind}")
        target = _request(f"release/{object_id}/")
    raise ConanException("Software Heritage release chain is too long")


def _download_tree(directory, path):
    bundle = f"vault/flat/swh:1:dir:{directory}/"
    try:
        status = _request(bundle)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        status = _request(bundle, method="POST")

    deadline = time.monotonic() + 300
    while status.get("status") in ("new", "pending"):
        if time.monotonic() >= deadline:
            raise ConanException(f"Timed out waiting for Software Heritage directory {directory}")
        time.sleep(2)
        status = _request(bundle)
    if status.get("status") != "done":
        raise ConanException(f"Software Heritage vault failed: {status.get('progress_message')}")

    request = Request(_API + bundle + "raw/", headers={"User-Agent": "conan-swh-fallback"})
    with urlopen(request, timeout=30) as response, open(path, "wb") as target:
        shutil.copyfileobj(response, target)


def _get_with_fallback(conanfile, url, *args, **kwargs):
    bound = _GET_SIGNATURE.bind(conanfile, url, *args, **kwargs)
    options = bound.arguments
    urls = list(url) if isinstance(url, (list, tuple)) else [url]
    origins = [_github_tag(item) for item in urls]
    if (not urls or any(item is None for item in origins)
            or any(item[1] != origins[0][1] for item in origins)
            or not options.get("strip_root", False)
            or options.get("pattern") or options.get("excludes")
            or options.get("extract_filter") not in (None, "data")):
        return _GET(conanfile, url, *args, **kwargs)

    # Conan normally uses the first URL to determine the temporary filename.
    if not options.get("filename"):
        options["filename"] = os.path.basename(urls[0])

    for source_url in urls:
        options["url"] = source_url
        try:
            return _GET(*bound.args, **bound.kwargs)
        except NotFoundException:
            conanfile.output.warning(f"Source not found: {source_url}")

    origin, tag = origins[0]
    conanfile.output.warning(
        "All source URLs returned 404. Trying Software Heritage; the reconstructed tree "
        "is not verified by the recipe's archive checksum."
    )
    try:
        if not hasattr(tarfile, "data_filter"):
            raise ConanException("Software Heritage fallback requires Python's tar data filter")
        configured_filter = conanfile.conf.get("tools.files.unzip:filter")
        if configured_filter and configured_filter != "data":
            raise ConanException("Software Heritage fallback requires the tar data filter")
        directory = _directory_for_tag(origin, tag)
        conanfile.output.warning(f"Using Software Heritage tree swh:1:dir:{directory}")
        with tempfile.TemporaryDirectory(prefix="conan-swh-") as folder:
            archive = os.path.join(folder, "source.tar.gz")
            _download_tree(directory, archive)
            unzip_options = {key: options[key] for key in
                             ("destination", "keep_permissions", "pattern", "excludes")
                             if key in options}
            unzip_options["strip_root"] = True
            unzip_options["extract_filter"] = "data"
            files.unzip(conanfile, archive, **unzip_options)
    except (HTTPError, OSError, ValueError, KeyError) as exc:
        raise ConanException(f"Software Heritage fallback failed: {exc}") from exc


def pre_source(conanfile):
    if os.environ.get("CONAN_SWH_FALLBACK") != "1" or not hasattr(conanfile, "source"):
        return
    source = conanfile.source
    globals_ = getattr(getattr(source, "__func__", None), "__globals__", None)
    if globals_ is None:
        conanfile.output.warning("Software Heritage fallback cannot inspect source() globals")
        return
    had_instance_source = "source" in vars(conanfile)
    instance_source = vars(conanfile).get("source")

    def wrapped_source():
        aliases = [name for name, value in globals_.items() if value is _GET]
        for name in aliases:
            globals_[name] = _get_with_fallback
        try:
            return source()
        finally:
            for name in aliases:
                if globals_.get(name) is _get_with_fallback:
                    globals_[name] = _GET
            if had_instance_source:
                conanfile.source = instance_source
            else:
                del conanfile.source

    conanfile.source = wrapped_source
