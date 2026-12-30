#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${1:-.data-repo}"
COMMIT_MSG="${2:-data: update $(date -u +%Y-%m-%dT%H:%M:%SZ)}"

if [ ! -d "$DATA_DIR/.git" ]; then
  echo "::error::Data repository directory '$DATA_DIR' is not a git checkout. Cannot push."
  exit 1
fi

ORIGIN_URL=$(git -C "$DATA_DIR" remote get-url origin)
case "$ORIGIN_URL" in
  *hn-pulse-data*) ;;
  *)
    echo "::error::Refusing to push: origin '$ORIGIN_URL' does not point to hn-pulse-data."
    exit 1
    ;;
esac

cd "$DATA_DIR"
git config user.name "github-actions[bot]"
git config user.email "github-actions[bot]@users.noreply.github.com"
git config pull.rebase true

# Only stage data repository paths that exist; never stage unrelated files
STAGE_DIRS=()
for d in articles snapshots article-history comments comment-stats daily rankings manifest reports; do
  if [ -e "$d" ]; then STAGE_DIRS+=("$d"); fi
done
if [ "${#STAGE_DIRS[@]}" -gt 0 ]; then
  git add -A -- "${STAGE_DIRS[@]}"
fi

if git diff --cached --quiet; then
  echo "No changes in data repository to commit; skipping commit and push."
  echo "HEAD_SHA=$(git rev-parse HEAD)"
  exit 0
fi

CHANGED_COUNT=$(git diff --cached --name-only | wc -l)
echo "Committing $CHANGED_COUNT changed files in data repository (incremental only)."
git commit -m "$COMMIT_MSG" >/dev/null

for attempt in 1 2 3 4; do
  if git push origin HEAD:main; then
    echo "Pushed data repository commit $(git rev-parse HEAD)"
    echo "HEAD_SHA=$(git rev-parse HEAD)"
    exit 0
  fi
  echo "Push attempt $attempt failed; fetching and rebasing onto origin/main before retry..."
  sleep $((attempt * 3))
  if ! git pull --rebase origin main; then
    echo "::error::git pull --rebase failed in data repository on attempt $attempt. Local commit preserved; aborting push without wiping data."
    exit 1
  fi
done

echo "::error::Failed to push data repository after 4 attempts. Local commits are intact on runner; existing remote data was never overwritten or cleared."
exit 1
