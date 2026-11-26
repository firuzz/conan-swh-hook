# Software Heritage source fallback

This experimental Conan 2 hook can recover a missing GitHub tag archive from
[Software Heritage](https://www.softwareheritage.org/) without a pre-existing
source backup.

## Installation and opt-in

Copy [hook_swh_fallback.py](extensions/hooks/hook_swh_fallback.py) to
`<CONAN_HOME>/extensions/hooks/`. Fallback is disabled by default; set
`CONAN_SWH_FALLBACK=1` in the environment running Conan to enable it. Unset
the variable to disable it again.

## Current support

This first version supports recipes that import `get` directly from
`conan.tools.files`, call it from the recipe's module, set `strip_root=True`,
and provide only GitHub `archive/refs/tags/<tag>.tar.gz` URLs for the same tag.
Calls with extraction patterns, excludes, or a non-`data` extraction filter
are not intercepted.
It requires Conan 2.31 and a Python version providing `tarfile.data_filter`.
It does not intercept `download()`, Git operations, module-qualified `get()`,
or helper modules. It uses Conan's internal `NotFoundException`, so compatibility
with other Conan versions is not guaranteed.

The hook tries the URLs in order and falls back only if each returns HTTP 404.
Other errors, including checksum mismatches, fail immediately. This differs
from Conan's usual mirror handling when an earlier mirror fails with a
non-404 error. Conan's normal behavior is unchanged when the hook is disabled
or the call is outside the supported pattern.

## Recovery and trust

After all supported source URLs return 404, the hook uses the repository in
the first URL and looks up the tag in its latest archived Git snapshot. It
logs the resolved directory SWHID, then downloads and extracts a Software
Heritage Vault bundle. If the bundle must be prepared, the hook waits up to
five minutes for cooking, in addition to time spent on network requests.

**Enabling fallback means trusting Software Heritage's tag resolution and
the returned bundle.** The Vault reconstructs a source tree, not the original
GitHub archive: the recipe's archive checksum cannot verify it. The hook
neither compares the resolved SWHID with an independently trusted identifier
nor recomputes the directory SWHID from the extracted files. Logging the
SWHID provides a reference, not verification.

A tag can change between archived snapshots, and the recovered tree can differ
from the original archive, for example because of generated files, submodules
or Git export attributes. Fallback therefore does not guarantee equivalent
or reproducible sources. Use it only when these trade-offs are acceptable.

If the tag or archived objects cannot be resolved, Vault cooking fails or
times out, or the bundle cannot be downloaded or extracted, the source
operation fails rather than reporting a successful fallback. Extraction uses
Python's `data` tar filter; it does not establish source authenticity.

The hook patches the recipe module's imported `get` aliases only while
`source()` runs and restores them even on failure. As this is process-global
Python state, concurrent executions of the same recipe module are unsupported.

## Tests

With Conan 2.31.2 installed, run the unit tests from the repository root:

```shell
python -m unittest discover -s tests -v
```

This is not yet a full compatibility or integration test suite.

## Security

See the [security policy](SECURITY.md) for private vulnerability reporting.

## License

This project is licensed under the [MIT License](LICENSE).
