#!/usr/bin/env bash
# Read-only snapshot of the project; does not stop or modify containers.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
umask 077
BACKUP_PARENT="${ROOT_DIR%/*}/open5gs-restart-backups"
mkdir -p "$BACKUP_PARENT"
BACKUP_DIR=$(mktemp -d "$BACKUP_PARENT/snapshot-$(date +%Y%m%d-%H%M%S)-XXXXXX")
git status --short > "$BACKUP_DIR/git-status.txt"
git rev-parse HEAD > "$BACKUP_DIR/git-head.txt"
git branch --show-current > "$BACKUP_DIR/git-branch.txt"
git diff HEAD --binary > "$BACKUP_DIR/uncommitted.patch"
git ls-files --others --exclude-standard -z > "$BACKUP_DIR/untracked-files.list"
tar --null -czf "$BACKUP_DIR/untracked-files.tar.gz" -T "$BACKUP_DIR/untracked-files.list"
if [ -f docker-open5gs/.env ]; then
    cp docker-open5gs/.env "$BACKUP_DIR/docker-open5gs.env"
fi
if [ -d validation-results ]; then
    cp -a validation-results "$BACKUP_DIR/validation-results"
fi
printf 'Snapshot complete: %s\n' "$BACKUP_DIR"
printf 'No containers, networks, database volumes, images or certificates were changed.\n'
printf 'This snapshot is not a MongoDB dump or certificate backup; those remain in place.\n'
