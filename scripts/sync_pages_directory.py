#!/usr/bin/env python3
"""Add unlisted HTML pages from danrades' branch-published Pages sites."""

import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

OWNER = "danrades"
REPOSITORY = "home"
API_ROOT = "https://api.github.com"
USER_AGENT = "danrades-pages-directory-sync"
INDEX_PATH = Path("index.html")
MANIFEST_PATH = Path("pages.json")


def github_json(url):
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"GitHub API request failed ({error.code}) for {url}: {body}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"GitHub API request failed for {url}: {error.reason}") from error


def raw_html(repo, branch, path):
    encoded_branch = urllib.parse.quote(branch, safe="/")
    encoded_path = urllib.parse.quote(path, safe="/-._~")
    url = f"https://raw.githubusercontent.com/{OWNER}/{repo}/{encoded_branch}/{encoded_path}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Could not read {repo}/{path} ({error.code})") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Could not read {repo}/{path}: {error.reason}") from error


def list_repositories():
    repos = []
    page = 1
    while True:
        url = (
            f"{API_ROOT}/users/{OWNER}/repos"
            f"?type=owner&per_page=100&page={page}"
        )
        batch = github_json(url)
        if not batch:
            return repos
        repos.extend(batch)
        if len(batch) < 100:
            return repos
        page += 1


def list_html_paths(repo, source):
    branch = source.get("branch")
    source_path = (source.get("path") or "").strip("/")
    if not branch:
        print(
            f"Skipping {repo['name']}: Pages is not published from a branch.",
            file=sys.stderr,
        )
        return []

    tree_url = (
        f"{API_ROOT}/repos/{OWNER}/{repo['name']}/git/trees/"
        f"{urllib.parse.quote(branch, safe='')}?recursive=1"
    )
    tree = github_json(tree_url)
    if tree.get("truncated"):
        raise RuntimeError(f"Repository tree is too large to scan: {repo['name']}")

    paths = []
    prefix = f"{source_path}/" if source_path else ""
    for item in tree.get("tree", []):
        path = item.get("path", "")
        if item.get("type") != "blob" or not path.lower().endswith(".html"):
            continue
        if prefix and not path.startswith(prefix):
            continue
        relative_path = path[len(prefix):] if prefix else path
        if any(part.startswith((".", "_")) for part in relative_path.split("/")):
            continue
        paths.append((branch, relative_path))
    return paths


class PageMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title_parts = []
        self.description = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() == "title":
            self.in_title = True
        if tag.lower() == "meta" and attrs.get("name", "").lower() == "description":
            self.description = attrs.get("content", "").strip()

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)


class HrefCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def normalized_url(url):
    parsed = urllib.parse.urlsplit(url)
    path = re.sub(r"/index\.html$", "/", parsed.path, flags=re.IGNORECASE)
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, "", ""))


def page_url(site_url, relative_path):
    base = site_url.rstrip("/") + "/"
    path = urllib.parse.quote(relative_path, safe="/-._~")
    if relative_path.lower().endswith("/index.html"):
        path = path[: -len("index.html")]
    elif relative_path.lower() == "index.html":
        path = ""
    return urllib.parse.urljoin(base, path)


def metadata_for(repo, branch, path):
    parser = PageMetadata()
    parser.feed(raw_html(repo["name"], branch, f"{repo['source_path']}/{path}".strip("/")))
    title = html.unescape(" ".join(" ".join(parser.title_parts).split()))
    if not title:
        title = Path(path).stem.replace("-", " ").replace("_", " ").strip().title()
    description = parser.description or repo.get("description") or f"HTML-Seite aus {repo['name']}."
    return title, description


def read_existing_pages(index_path, manifest_path):
    index_parser = HrefCollector()
    index_parser.feed(index_path.read_text(encoding="utf-8"))
    known_urls = {normalized_url(url) for url in index_parser.hrefs}

    if manifest_path.exists():
        existing_pages = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        existing_pages = []
    if not isinstance(existing_pages, list):
        raise ValueError(f"{manifest_path} must contain a JSON array")

    for entry in existing_pages:
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise ValueError(f"{manifest_path} contains an invalid page entry")
        known_urls.add(normalized_url(entry["url"]))
    return existing_pages, known_urls


def discover_pages(index_path=INDEX_PATH, manifest_path=MANIFEST_PATH):
    existing_pages, known_urls = read_existing_pages(index_path, manifest_path)
    discovered = list(existing_pages)
    new_pages = []

    for repo in list_repositories():
        if repo.get("name") == REPOSITORY or not repo.get("has_pages"):
            continue

        pages = github_json(f"{API_ROOT}/repos/{OWNER}/{repo['name']}/pages")
        source = pages.get("source") or {}
        branch = source.get("branch")
        if not branch:
            print(
                f"Skipping {repo['name']}: Pages is not published from a branch.",
                file=sys.stderr,
            )
            continue

        repo_info = dict(repo, source_path=(source.get("path") or "").strip("/"))
        site_url = pages.get("html_url")
        if not site_url:
            raise RuntimeError(f"Pages URL is missing for {repo['name']}")

        for page_branch, path in list_html_paths(repo_info, source):
            url = normalized_url(page_url(site_url, path))
            if url in known_urls:
                continue
            title, description = metadata_for(repo_info, page_branch, path)
            entry = {
                "repository": repo["name"],
                "path": path,
                "title": title,
                "description": description,
                "url": url,
            }
            discovered.append(entry)
            new_pages.append(entry)
            known_urls.add(url)

    discovered.sort(key=lambda entry: (entry["repository"].casefold(), entry["path"].casefold()))
    return discovered, new_pages


def sync_directory(index_path=INDEX_PATH, manifest_path=MANIFEST_PATH):
    pages, new_pages = discover_pages(index_path, manifest_path)
    serialized = json.dumps(pages, ensure_ascii=False, indent=2) + "\n"
    current = manifest_path.read_text(encoding="utf-8") if manifest_path.exists() else ""
    if serialized != current:
        manifest_path.write_text(serialized, encoding="utf-8")
    return new_pages


def main():
    new_pages = sync_directory()
    print(f"Added {len(new_pages)} new HTML page(s) to {MANIFEST_PATH}.")
    for page in new_pages:
        print(f"- {page['repository']}/{page['path']}: {page['url']}")


if __name__ == "__main__":
    main()
