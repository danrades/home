import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import sync_pages_directory


class SyncPagesDirectoryTests(unittest.TestCase):
    def test_discovers_unlisted_pages_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index_path = root / "index.html"
            manifest_path = root / "pages.json"
            index_path.write_text(
                '<a href="https://danrades.github.io/project/">Project</a>',
                encoding="utf-8",
            )
            manifest_path.write_text("[]\n", encoding="utf-8")

            def fake_github_json(url):
                if url.startswith("https://api.github.com/users/danrades/repos?"):
                    return [
                        {
                            "name": "project",
                            "has_pages": True,
                            "description": "A test project",
                        }
                    ]
                if url == "https://api.github.com/repos/danrades/project/pages":
                    return {
                        "html_url": "https://danrades.github.io/project/",
                        "source": {"branch": "main", "path": "/"},
                    }
                if url.endswith("/git/trees/main?recursive=1"):
                    return {
                        "truncated": False,
                        "tree": [
                            {"type": "blob", "path": "index.html"},
                            {"type": "blob", "path": "module-1.html"},
                            {"type": "blob", "path": "README.md"},
                        ],
                    }
                self.fail(f"Unexpected GitHub API URL: {url}")

            with (
                patch.object(sync_pages_directory, "github_json", side_effect=fake_github_json),
                patch.object(
                    sync_pages_directory,
                    "raw_html",
                    return_value=(
                        "<html><head><title>Module 1</title>"
                        '<meta name="description" content="First module"></head></html>'
                    ),
                ),
            ):
                first_run = sync_pages_directory.sync_directory(index_path, manifest_path)
                second_run = sync_pages_directory.sync_directory(index_path, manifest_path)

            pages = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(first_run), 1)
            self.assertEqual(second_run, [])
            self.assertEqual(
                pages,
                [
                    {
                        "repository": "project",
                        "path": "module-1.html",
                        "title": "Module 1",
                        "description": "First module",
                        "url": "https://danrades.github.io/project/module-1.html",
                    }
                ],
            )

    def test_ignores_pages_outside_the_published_source_directory(self):
        source = {"branch": "main", "path": "docs"}
        repo = {"name": "project"}
        with patch.object(
            sync_pages_directory,
            "github_json",
            return_value={
                "truncated": False,
                "tree": [
                    {"type": "blob", "path": "docs/index.html"},
                    {"type": "blob", "path": "docs/lesson.html"},
                    {"type": "blob", "path": "src/draft.html"},
                ],
            },
        ):
            self.assertEqual(
                sync_pages_directory.list_html_paths(repo, source),
                [("main", "index.html"), ("main", "lesson.html")],
            )


if __name__ == "__main__":
    unittest.main()
