#!/usr/bin/env python3
"""Checks that a running dashboard serves everything its page loads (CI docker and stack jobs).

    dashboard_assets.py http://localhost:8090

Fetches the page, then every /assets/... file it references, following references from the
stylesheets and scripts too (the fonts). Fails unless all of them load and the page has its
script, stylesheet, both weights of Space Grotesk and of Inter, both brand marks (light and
dark; small enough that Vite inlines them into the script as data: URIs) and the favicon:
proof that the image really contains the frontend build, so the page works offline.
Standard library only.
"""

from __future__ import annotations

import re
import sys
import urllib.request
from collections.abc import Callable

ASSET_RE = re.compile(r"/assets/[A-Za-z0-9._-]+")
# What the page needs, as patterns over the asset paths (Vite adds a content hash).
REQUIRED = {
    "script": r"\.js$",
    "stylesheet": r"\.css$",
    "font 400": r"space-grotesk-latin-400-normal-.*\.woff2$",
    "font 600": r"space-grotesk-latin-600-normal-.*\.woff2$",
    "text font 400": r"inter-latin-400-normal-.*\.woff2$",
    "text font 600": r"inter-latin-600-normal-.*\.woff2$",
}
# The brand mark SVG, as Vite inlines it (URL-encoded) into the script.
MARK = "aria-label='Pulsewatch'"

Fetch = Callable[[str], bytes]


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=10) as resp:
        body: bytes = resp.read()
        return body


def crawl(base: str, get: Fetch = fetch) -> tuple[set[str], list[str]]:
    """Every asset path reachable from the page, and the problems found."""
    problems: list[str] = []
    index = get(f"{base}/").decode()
    if "<title>Pulsewatch</title>" not in index:
        problems.append("page title is not Pulsewatch")
    if 'href="/favicon.svg"' not in index:
        problems.append("page has no /favicon.svg icon")
    elif not get(f"{base}/favicon.svg").startswith(b"<svg"):
        problems.append("/favicon.svg is not an SVG")
    seen: set[str] = set()  # loaded fine
    visited: set[str] = set()
    marks = 0
    todo = sorted(set(ASSET_RE.findall(index)))
    while todo:
        path = todo.pop()
        if path in visited:
            continue
        visited.add(path)
        try:
            body = get(f"{base}{path}")
        except OSError as e:
            problems.append(f"{path}: {e}")
            continue
        seen.add(path)
        if path.endswith((".css", ".js")):
            text = body.decode()
            marks += text.count(MARK)
            todo += [p for p in ASSET_RE.findall(text) if p not in visited]
    for what, pattern in REQUIRED.items():
        if not any(re.search(pattern, p) for p in seen):
            problems.append(f"no {what} among {sorted(seen)}")
    if marks < 2:
        problems.append(f"the script has {marks} of the 2 brand marks (light and dark)")
    return seen, problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    base = (args[0] if args else "http://localhost:8090").rstrip("/")
    seen, problems = crawl(base)
    for p in problems:
        print(f"::error title=dashboard assets::{p}")
    if problems:
        return 1
    print(f"dashboard at {base} serves the page and all {len(seen)} assets it uses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
