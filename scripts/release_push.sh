#!/usr/bin/env bash
# Push the scanned image to a registry, then prove what landed there: delete every local
# copy, pull it back by digest, start it, and check /healthz reports the expected version.
#
#   scripts/release_push.sh <local-image> <target-ref> <expected-version>
#   scripts/release_push.sh pulsewatch:release ghcr.io/gigaflippy/pulsewatch:v0.1.0 0.1.0
#
# The release job runs it against ghcr.io on a v* tag; the release-dry-run job runs the very
# same script against a throwaway registry on the runner, so every PR exercises this path.
# Prints digest=sha256:... (and appends it to $GITHUB_OUTPUT when set).
set -euo pipefail

if [ $# -ne 3 ]; then
  echo "usage: $0 <local-image> <target-ref> <expected-version>" >&2
  exit 2
fi
src=$1 target=$2 version=$3
repo=${target%:*} # registry/owner/name, tag stripped

docker tag "$src" "$target"
docker push "$target"
pinned=$(docker inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$target" \
  | grep -m1 "^${repo}@sha256:" || true)
if [ -z "$pinned" ]; then
  echo "::error title=Release push::no ${repo}@sha256 digest after pushing ${target}"
  exit 1
fi
digest=${pinned#*@}

# Only the registry's copy is left after this, so the checks below test what was published.
docker image rm "$target" "$src" >/dev/null
docker pull "$pinned"

name=pulsewatch-release-check
docker rm -f "$name" >/dev/null 2>&1 || true
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -p 127.0.0.1:18000:8000 \
  -v "$(pwd)/targets.example.yaml:/config/targets.yaml:ro" \
  -e PULSEWATCH_SCHEDULER_ENABLED=false "$pinned" >/dev/null
health=
for _ in $(seq 1 30); do
  health=$(curl -fs 127.0.0.1:18000/healthz) && break
  sleep 1
done
if [ -z "$health" ]; then
  docker logs "$name" || true
  echo "::error title=Release check::${pinned} did not answer /healthz"
  exit 1
fi
got=$(printf '%s' "$health" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
if [ "$got" != "$version" ]; then
  echo "::error title=Release check::${pinned} reports version ${got}, expected ${version}"
  exit 1
fi
echo "::notice title=Release check::Pulled ${pinned} back from the registry; /healthz reports version ${got}."

echo "digest=${digest}"
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "digest=${digest}" >>"$GITHUB_OUTPUT"
fi
