import io
import os
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from conan.errors import ConanException
from conan.internal.errors import NotFoundException
from conan.tools.files import get as recipe_get

from extensions.hooks import hook_swh_fallback as hook


URLS = [
    "https://github.com/example-owner/example-project/archive/refs/tags/v1.2.3.tar.gz",
    "https://github.com/example-mirror/example-project/archive/refs/tags/v1.2.3.tar.gz",
]
TREE = "d" * 40


class Output:
    def warning(self, message):
        pass

    def info(self, message):
        pass


class Recipe:
    output = Output()
    conf = {}

    def __init__(self, destination):
        self.destination = destination

    def source(self):
        recipe_get(self, URLS, sha256="expected", strip_root=True,
                   destination=self.destination,
                   filename=os.path.join(self.destination, "upstream.tar.gz"))


def write_bundle(path):
    with tarfile.open(path, "w:gz") as archive:
        root = tarfile.TarInfo("tree")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        content = b"archived source"
        entry = tarfile.TarInfo("tree/source.txt")
        entry.size = len(content)
        archive.addfile(entry, io.BytesIO(content))


class FallbackTests(unittest.TestCase):
    def test_both_missing_extracts_tree_and_restores_alias(self):
        seen = []

        def missing(conanfile, url, filename, **kwargs):
            seen.append(url)
            raise NotFoundException(url)

        with tempfile.TemporaryDirectory() as destination:
            recipe = Recipe(destination)
            with patch.dict(os.environ, {"CONAN_SWH_FALLBACK": "1"}), \
                    patch("conan.tools.files.files.download", side_effect=missing), \
                    patch.object(hook, "_directory_for_tag", return_value=TREE) as resolve, \
                    patch.object(hook, "_download_tree", side_effect=lambda _, path: write_bundle(path)):
                hook.pre_source(recipe)
                recipe.source()
            with open(os.path.join(destination, "source.txt"), "rb") as source:
                self.assertEqual(source.read(), b"archived source")
            self.assertEqual(seen, URLS)
            resolve.assert_called_once_with("https://github.com/example-owner/example-project", "v1.2.3")
            self.assertIs(recipe_get, hook._GET)
            self.assertNotIn("source", vars(recipe))

    def test_integrity_failure_does_not_fall_back_and_restores_alias(self):
        with tempfile.TemporaryDirectory() as destination:
            recipe = Recipe(destination)
            with patch.dict(os.environ, {"CONAN_SWH_FALLBACK": "1"}), \
                    patch("conan.tools.files.files.download",
                          side_effect=ConanException("sha256 hash failed")), \
                    patch.object(hook, "_directory_for_tag") as resolve:
                hook.pre_source(recipe)
                with self.assertRaisesRegex(ConanException, "sha256 hash failed"):
                    recipe.source()
            resolve.assert_not_called()
            self.assertIs(recipe_get, hook._GET)
            self.assertNotIn("source", vars(recipe))

    def test_second_mirror_success_does_not_use_swh(self):
        def download(conanfile, url, filename, **kwargs):
            if url == URLS[0]:
                raise NotFoundException(url)
            write_bundle(filename)

        with tempfile.TemporaryDirectory() as destination:
            recipe = Recipe(destination)
            with patch.dict(os.environ, {"CONAN_SWH_FALLBACK": "1"}), \
                    patch("conan.tools.files.files.download", side_effect=download), \
                    patch.object(hook, "_directory_for_tag") as resolve:
                hook.pre_source(recipe)
                recipe.source()
            self.assertTrue(os.path.isfile(os.path.join(destination, "source.txt")))
            resolve.assert_not_called()

    def test_unsupported_call_uses_original_get(self):
        with patch.object(hook, "_GET", return_value="original") as original:
            self.assertEqual(hook._get_with_fallback(object(), URLS, strip_root=False), "original")
            self.assertEqual(hook._get_with_fallback(
                object(), URLS, strip_root=True, pattern="*.cpp"), "original")
            self.assertEqual(original.call_count, 2)

    def test_resolves_annotated_tag_and_requires_exact_branch(self):
        snapshot, release, revision = "a" * 40, "b" * 40, "c" * 40
        responses = [
            {"snapshot": snapshot},
            {"branches": {"refs/tags/v1.2.3": {"target_type": "release", "target": release}}},
            {"target_type": "revision", "target": revision},
            {"directory": TREE},
        ]
        with patch.object(hook, "_request", side_effect=responses):
            self.assertEqual(hook._directory_for_tag("https://github.com/org/repo", "v1.2.3"), TREE)
        with patch.object(hook, "_request", side_effect=[
                {"snapshot": snapshot}, {"branches": {"refs/tags/v1.25": {}}}]):
            with self.assertRaisesRegex(ConanException, "does not contain tag"):
                hook._directory_for_tag("https://github.com/org/repo", "v1.2.3")

    def test_vault_failure_is_reported(self):
        not_found = HTTPError("https://example.test", 404, "missing", {}, None)
        with patch.object(hook, "_request", side_effect=[
                not_found, {"status": "failed", "progress_message": "cooking failed"}]):
            with self.assertRaisesRegex(ConanException, "cooking failed"):
                hook._download_tree(TREE, "unused")

    def test_vault_cooks_and_downloads_bundle(self):
        not_found = HTTPError("https://example.test", 404, "missing", {}, None)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(hook, "_request", side_effect=[
                    not_found, {"status": "pending"}, {"status": "done"}]) as request, \
                patch.object(hook.time, "sleep"), \
                patch.object(hook, "urlopen", return_value=io.BytesIO(b"bundle")):
            path = os.path.join(folder, "bundle.tar.gz")
            hook._download_tree(TREE, path)
            with open(path, "rb") as bundle:
                self.assertEqual(bundle.read(), b"bundle")
            self.assertEqual(request.call_args_list[1].kwargs["method"], "POST")

    def test_disabled_does_not_modify_recipe(self):
        recipe = Recipe(".")
        with patch.dict(os.environ, {"CONAN_SWH_FALLBACK": "0"}):
            hook.pre_source(recipe)
        self.assertNotIn("source", vars(recipe))


if __name__ == "__main__":
    unittest.main()
