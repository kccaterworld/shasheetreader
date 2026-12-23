#!/usr/bin/env bash
# Fill DEST with the Hugging Face Space's files: what the Docker image needs, as committed, and
# the Space card as README.md. Everything else in DEST is removed except .git and .gitattributes.
# Usage: deploy/space-tree.sh DEST
set -euo pipefail
dest=${1:?usage: deploy/space-tree.sh DEST}
root=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$dest"
dest=$(cd "$dest" && pwd)
find "$dest" -mindepth 1 -maxdepth 1 ! -name .git ! -name .gitattributes -exec rm -rf {} +
cd "$root"
git ls-files -z -- Dockerfile .dockerignore pyproject.toml uv.lock src frontend \
    eval/corpus/mutopia/1828/score.pdf | xargs -0 cp --parents -t "$dest"
cp deploy/space/README.md "$dest/README.md"
