"""Release metadata for CI: which version is being released, where the image goes, and the notes.

The release pipeline (the ``release`` and ``release-dry-run`` jobs in ci.yml) runs this twice:

    # 1. What is being released? Writes version/tag/image/mode to $GITHUB_OUTPUT.
    python scripts/release_meta.py meta --ref "$GITHUB_REF" --repository "$GITHUB_REPOSITORY" \\
        --github-output "$GITHUB_OUTPUT"

    # 2. After the push: release notes with the pull command and the pinned digest.
    python scripts/release_meta.py notes --tag v0.1.0 --image ghcr.io/gigaflippy/pulsewatch \\
        --digest sha256:... --sha "$GITHUB_SHA" --sbom scan/sbom.cdx.json > notes.md

Rules, so a release can't silently ship the wrong thing:

* The version lives in two places, ``pyproject.toml`` and ``src/pulsewatch/__init__.py``
  (what ``/healthz`` reports). They must agree.
* On a tag push (``refs/tags/v*``) the tag must be exactly ``v`` + that version, e.g. ``v0.1.0``
  for version ``0.1.0``. Tagging ``v0.2.0`` while the code still says 0.1.0 fails here, before
  anything is published. Only plain ``X.Y.Z`` versions are released.
* Anything else (a branch push, a pull request) is a dry run of the same version: the
  pipeline does every step except the public push and the GitHub release.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = "ghcr.io"
TAG_PREFIX = "refs/tags/"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
INIT_VERSION_RE = re.compile(r"^__version__\s*=\s*[\"']([^\"']+)[\"']", re.M)


class ReleaseError(Exception):
    """The release can't go ahead; the message says why and how to fix it."""


@dataclass(frozen=True)
class Release:
    version: str
    tag: str
    image: str  # registry/owner/name, no tag
    mode: str  # "release" on a v* tag, "dry-run" otherwise

    def outputs(self) -> dict[str, str]:
        return {"version": self.version, "tag": self.tag, "image": self.image, "mode": self.mode}


def read_version(root: Path = ROOT) -> str:
    """The package version, after checking pyproject.toml and __init__.py agree."""
    project = str(tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"])
    m = INIT_VERSION_RE.search((root / "src" / "pulsewatch" / "__init__.py").read_text())
    if not m:
        raise ReleaseError("src/pulsewatch/__init__.py has no __version__ line")
    if m.group(1) != project:
        raise ReleaseError(
            f"version mismatch: pyproject.toml says {project}, "
            f"src/pulsewatch/__init__.py says {m.group(1)}; make them the same"
        )
    if not VERSION_RE.match(project):
        raise ReleaseError(f"version {project!r} is not X.Y.Z; only plain versions are released")
    return project


def resolve(ref: str, repository: str, version: str) -> Release:
    """Work out what this run releases from the git ref that triggered it."""
    if "/" not in repository:
        raise ReleaseError(f"repository {repository!r} is not owner/name")
    # Registries only accept lowercase names; GitHub owners can have capitals.
    image = f"{REGISTRY}/{repository.lower()}"
    expected = f"v{version}"
    if not ref.startswith(TAG_PREFIX):
        return Release(version, expected, image, "dry-run")
    tag = ref[len(TAG_PREFIX) :]
    if tag != expected:
        raise ReleaseError(
            f"tag {tag} does not match the code's version {version} (expected {expected}). "
            f"Bump the version in pyproject.toml and src/pulsewatch/__init__.py, merge, "
            f"then tag that commit; or delete the tag: git push --delete origin {tag}"
        )
    return Release(version, tag, image, "release")


def sbom_components(path: Path) -> int:
    return len(json.loads(path.read_text()).get("components") or [])


def notes(tag: str, image: str, digest: str, sha: str, components: int) -> str:
    """Release notes body. GitHub's generated changelog is appended after it."""
    return f"""\
Container image, built, scanned and pushed by CI from commit {sha}:

```sh
docker pull {image}:{tag}
# or pinned to exactly this build:
docker pull {image}@{digest}
```

Run it with the example targets:

```sh
docker run --rm -p 8000:8000 \\
  -v "$PWD/targets.example.yaml:/config/targets.yaml:ro" \\
  {image}:{tag}
```

Attached:

- `sbom.cdx.json`: CycloneDX SBOM, every package in the image with its version \
({components} components).
- `trivy.txt`: the Trivy vulnerability report at release time. The release is blocked on any \
critical vulnerability that has a fix.
"""


def _write_outputs(outputs: dict[str, str], path: str | None) -> None:
    lines = "".join(f"{k}={v}\n" for k, v in outputs.items())
    if path:
        with open(path, "a") as f:
            f.write(lines)
    print(lines, end="")


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("meta", help="version, tag, image and mode for this run")
    m.add_argument("--ref", required=True, help="the git ref, e.g. $GITHUB_REF")
    m.add_argument("--repository", required=True, help="owner/name, e.g. $GITHUB_REPOSITORY")
    m.add_argument("--github-output", help="append key=value lines here ($GITHUB_OUTPUT)")
    n = sub.add_parser("notes", help="release notes markdown on stdout")
    n.add_argument("--tag", required=True)
    n.add_argument("--image", required=True, help="registry/owner/name, no tag")
    n.add_argument("--digest", required=True, help="sha256:... of the pushed image")
    n.add_argument("--sha", required=True, help="the commit the image was built from")
    n.add_argument("--sbom", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "meta":
            release = resolve(args.ref, args.repository, read_version(root))
            _write_outputs(release.outputs(), args.github_output)
        else:
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
                raise ReleaseError(f"digest {args.digest!r} is not sha256:<64 hex>")
            components = sbom_components(args.sbom)
            print(notes(args.tag, args.image, args.digest, args.sha, components), end="")
    except ReleaseError as e:
        print(f"::error title=Release blocked::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
