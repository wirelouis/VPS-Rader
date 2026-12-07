#!/bin/sh
# Run from an extracted v0.5.0 archive on a host with GitHub access.
# Uses existing Git authentication. Never stores or requests a token.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
remote=https://github.com/wirelouis/VPS-Rader.git
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
git clone "$remote" "$work/repo"
cd "$work/repo"
# Do not replace unrelated repository contents or overwrite a previous import.
if git rev-parse --verify HEAD >/dev/null 2>&1; then
    if [ "$(git branch --show-current)" != main ]; then echo 'Expected main branch; refusing import' >&2; exit 1; fi
    if git ls-files | grep -v -x README.md | grep -q .; then echo 'Repository contains more than its initial README; refusing import' >&2; exit 1; fi
else
    git checkout -B main
fi
# Copy only the shipped public source, not the caller's runtime .env or state.
for file in app.py inventory.py discovery.py registry.py features.py make_seed.py test_app.py test_hardening.py test_p2_p3.py test_diagnostics.py Dockerfile compose.yaml .env.example .dockerignore .gitignore README.md HANDOFF.md RELEASE-P0-P1.md RELEASE-P2-P3.md RELEASE-P4.md RELEASE-P5.md; do
    cp "$root/$file" "$file"
done
for dir in data web tools .github; do
    mkdir -p "$dir"
    (cd "$root" && tar --exclude=__pycache__ --exclude='*.pyc' -cf - "$dir") | tar -xf -
done
mkdir -p verification
cp "$root/verification/offline-tests-p5.txt" verification/
git add --all
if git diff --cached --quiet; then echo 'No changes to import'; exit 0; fi
git commit -m 'Import VPS Radar v0.5.0 and live diagnostics'
git push origin HEAD:main
