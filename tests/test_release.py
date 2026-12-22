"""Release pipeline (roadmap item 7, D-005): version/tag rules, notes, and the CI jobs."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.helpers import load_script

ROOT = Path(__file__).resolve().parent.parent
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
JOBS = CI["jobs"]
DIGEST = "sha256:" + "ab" * 32

release_meta = load_script("release_meta")


def _project(tmp_path: Path, pyproject: str = "0.3.1", init: str | None = "0.3.1") -> Path:
    toml = f'[project]\nname = "pulsewatch"\nversion = "{pyproject}"\n'
    pkg = tmp_path / "src" / "pulsewatch"
    pkg.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(toml)
    body = '"""Pulsewatch."""\n' + (f'__version__ = "{init}"\n' if init is not None else "")
    (pkg / "__init__.py").write_text(body)
    return tmp_path


# --- version ------------------------------------------------------------------------------


def test_repo_versions_agree():
    from pulsewatch import __version__

    assert release_meta.read_version() == __version__


def test_read_version(tmp_path):
    assert release_meta.read_version(_project(tmp_path)) == "0.3.1"


def test_version_mismatch_is_refused(tmp_path):
    with pytest.raises(release_meta.ReleaseError, match="pyproject.toml says 0.3.1.*says 0.3.0"):
        release_meta.read_version(_project(tmp_path, init="0.3.0"))


def test_missing_dunder_version_is_refused(tmp_path):
    with pytest.raises(release_meta.ReleaseError, match="no __version__"):
        release_meta.read_version(_project(tmp_path, init=None))


@pytest.mark.parametrize("version", ["0.3", "0.3.1rc1", "0.3.1.dev0", "v0.3.1"])
def test_only_plain_versions_are_released(tmp_path, version):
    with pytest.raises(release_meta.ReleaseError, match="not X.Y.Z"):
        release_meta.read_version(_project(tmp_path, pyproject=version, init=version))


# --- ref -> release -----------------------------------------------------------------------


@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/pull/12/merge", "refs/heads/v0.3.1"])
def test_non_tag_refs_are_dry_runs(ref):
    r = release_meta.resolve(ref, "gigaflippy/pulsewatch", "0.3.1")
    assert r == release_meta.Release("0.3.1", "v0.3.1", "ghcr.io/gigaflippy/pulsewatch", "dry-run")


def test_matching_tag_is_a_release():
    r = release_meta.resolve("refs/tags/v0.3.1", "gigaflippy/pulsewatch", "0.3.1")
    assert r.mode == "release"
    assert r.outputs() == {
        "version": "0.3.1",
        "tag": "v0.3.1",
        "image": "ghcr.io/gigaflippy/pulsewatch",
        "mode": "release",
    }


@pytest.mark.parametrize("tag", ["v0.3.2", "0.3.1", "v0.3.1-rc.1", "v0.3"])
def test_tag_must_equal_v_plus_version(tag):
    with pytest.raises(release_meta.ReleaseError, match=f"tag {tag} does not match.*v0.3.1"):
        release_meta.resolve(f"refs/tags/{tag}", "gigaflippy/pulsewatch", "0.3.1")


def test_image_name_is_lowercased():
    r = release_meta.resolve("refs/heads/x", "GigaFlippy/PulseWatch", "1.0.0")
    assert r.image == "ghcr.io/gigaflippy/pulsewatch"


def test_repository_must_be_owner_slash_name():
    with pytest.raises(release_meta.ReleaseError, match="not owner/name"):
        release_meta.resolve("refs/heads/x", "pulsewatch", "1.0.0")


# --- notes --------------------------------------------------------------------------------


def _sbom(tmp_path: Path, n: int | None) -> Path:
    p = tmp_path / "sbom.cdx.json"
    p.write_text(json.dumps({"bomFormat": "CycloneDX", "components": [{}] * n} if n else {}))
    return p


def test_notes_carry_pull_commands_digest_and_sbom_size(tmp_path):
    text = release_meta.notes("v0.3.1", "ghcr.io/gigaflippy/pulsewatch", DIGEST, "abc123", 120)
    assert "docker pull ghcr.io/gigaflippy/pulsewatch:v0.3.1\n" in text
    assert f"docker pull ghcr.io/gigaflippy/pulsewatch@{DIGEST}\n" in text
    assert "from commit abc123" in text
    assert "(120 components)" in text
    assert "`trivy.txt`" in text


def test_sbom_components(tmp_path):
    assert release_meta.sbom_components(_sbom(tmp_path, 7)) == 7
    assert release_meta.sbom_components(_sbom(tmp_path, None)) == 0


# --- CLI ----------------------------------------------------------------------------------


def test_main_meta_writes_github_output(tmp_path, capsys):
    out = tmp_path / "out"
    out.write_text("earlier=1\n")
    root = _project(tmp_path / "repo")
    argv = ["meta", "--ref", "refs/tags/v0.3.1", "--repository", "o/p", "--github-output", str(out)]
    assert release_meta.main(argv, root=root) == 0
    expected = "version=0.3.1\ntag=v0.3.1\nimage=ghcr.io/o/p\nmode=release\n"
    assert out.read_text() == "earlier=1\n" + expected
    assert capsys.readouterr().out == expected


def test_main_meta_without_output_file(capsys):
    assert release_meta.main(["meta", "--ref", "refs/heads/x", "--repository", "o/p"]) == 0
    assert "mode=dry-run\n" in capsys.readouterr().out


def test_main_blocks_wrong_tag_with_annotation(tmp_path, capsys):
    root = _project(tmp_path)
    argv = ["meta", "--ref", "refs/tags/v9.9.9", "--repository", "o/p"]
    assert release_meta.main(argv, root=root) == 1
    assert capsys.readouterr().out.startswith("::error title=Release blocked::tag v9.9.9")


def _notes_argv(sbom: Path, digest: str = DIGEST) -> list[str]:
    args = {"--tag": "v1.0.0", "--image": "ghcr.io/o/p", "--digest": digest, "--sha": "abc"}
    return ["notes", *[x for kv in args.items() for x in kv], "--sbom", str(sbom)]


def test_main_notes(tmp_path, capsys):
    assert release_meta.main(_notes_argv(_sbom(tmp_path, 3))) == 0
    assert "(3 components)" in capsys.readouterr().out


def test_main_notes_rejects_a_bad_digest(tmp_path, capsys):
    assert release_meta.main(_notes_argv(_sbom(tmp_path, 3), digest="sha256:nope")) == 1
    assert "is not sha256:<64 hex>" in capsys.readouterr().out


# --- release_push.sh ----------------------------------------------------------------------

PUSH = ROOT / "scripts" / "release_push.sh"


def test_push_script_is_executable_valid_bash():
    assert os.access(PUSH, os.X_OK)
    subprocess.run(["bash", "-n", str(PUSH)], check=True)


def test_push_script_usage():
    r = subprocess.run([str(PUSH), "only-one-arg"], capture_output=True, text=True)
    assert r.returncode == 2
    assert "usage:" in r.stderr


def test_push_script_checks_what_the_registry_holds():
    text = PUSH.read_text()
    # Local copies are deleted before the pull, so the smoke test runs the pushed image.
    assert text.index('docker image rm "$target" "$src"') < text.index('docker pull "$pinned"')
    assert '"$pinned" >/dev/null' in text  # runs by digest, not by the mutable tag
    assert '["version"]' in text


# --- CI jobs ------------------------------------------------------------------------------


def _runs(job: dict) -> str:
    return "\n".join(s.get("run", "") for s in job["steps"])


def test_tags_trigger_the_pipeline():
    assert CI[True]["push"]["tags"] == ["v*"]  # PyYAML reads the `on:` key as True


def test_release_waits_for_every_other_job():
    others = set(JOBS) - {"release", "release-dry-run"}
    assert set(JOBS["release"]["needs"]) == others


def test_only_the_tag_job_can_write():
    assert CI["permissions"] == {"contents": "read"}
    assert JOBS["release"]["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert JOBS["release"]["permissions"] == {"contents": "write", "packages": "write"}
    for name, job in JOBS.items():
        if name != "release":
            assert "permissions" not in job, name


def test_dry_run_never_runs_on_tags_and_never_publishes():
    job = JOBS["release-dry-run"]
    assert job["if"] == "${{ !startsWith(github.ref, 'refs/tags/') }}"
    runs = _runs(job)
    assert "ghcr.io" not in runs and "docker login" not in runs
    assert "gh release" not in runs
    assert '"localhost:5000/' in runs
    assert job["services"]["registry"]["ports"] == ["5000:5000"]


def test_dry_run_rehearses_the_same_steps_as_the_release():
    dry, real = _runs(JOBS["release-dry-run"]), _runs(JOBS["release"])
    for snippet in [
        "scripts/release_meta.py meta",
        "make scan IMAGE=pulsewatch:release",
        "org.opencontainers.image.source=",
        "scripts/release_push.sh pulsewatch:release",
        "scripts/release_meta.py notes",
    ]:
        assert snippet in dry and snippet in real, snippet


def test_release_guards_and_attachments():
    runs = _runs(JOBS["release"])
    assert JOBS["release"]["steps"][0]["with"]["fetch-depth"] == 0
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" FETCH_HEAD' in runs
    assert 'gh release create "$TAG" scan/sbom.cdx.json scan/trivy.txt --verify-tag' in runs
    assert "--generate-notes" in runs
    assert "latest" not in runs  # version tags only (D-005)


def test_make_scan_takes_build_flags():
    text = (ROOT / "Makefile").read_text()
    assert "docker build $(DOCKER_BUILD_FLAGS) -t $(IMAGE) ." in text
