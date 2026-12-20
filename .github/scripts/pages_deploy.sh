#!/usr/bin/env bash
set -euo pipefail

repo=$1
mode=$2
dry_run=$3
shift 3

if [[ "$mode" != publish && "$mode" != index ]] || [[ "$dry_run" != true && "$dry_run" != false ]]; then
  echo "Invalid deployment mode or dry-run value" >&2
  exit 1
fi

stage=
cleanup() {
  if [[ -n "$stage" ]]; then
    git -C "$repo" worktree remove --force "$stage"
    stage=
  fi
}
trap cleanup EXIT

for attempt in 1 2 3; do
  git -C "$repo" fetch origin '+refs/heads/agents/pages-test-20261220:refs/remotes/origin/agents/pages-test-20261220'
  expected=$(git -C "$repo" rev-parse refs/remotes/origin/agents/pages-test-20261220)
  stage=$(mktemp -d "${RUNNER_TEMP:?}/pages-worktree.XXXXXX")
  git -C "$repo" worktree add --detach "$stage" "$expected"

  "$@" "$stage"
  git -C "$stage" add --all
  tree=$(git -C "$stage" write-tree)
  if [[ "$dry_run" == true ]]; then
    echo "Dry run: validated Pages tree $tree without publishing"
    exit 0
  fi
  if [[ "$mode" == index ]]; then
    commit=$(git -C "$stage" commit-tree "$tree" -p "$expected" -m 'Update GitHub Pages landing page')
  else
    mapfile -t roots < <(git -C "$stage" rev-list --max-parents=0 "$expected")
    if [[ ${#roots[@]} -ne 1 ]]; then
      echo "Expected exactly one Pages root commit" >&2
      exit 1
    fi
    commit=$(git -C "$stage" commit-tree "$tree" -p "${roots[0]}" -m 'Publish projectM Android artifacts')
  fi

  if git -C "$repo" push "--force-with-lease=refs/heads/agents/pages-test-20261220:$expected" \
      origin "$commit:refs/heads/agents/pages-test-20261220"; then
    exit 0
  fi
  echo "Pages push failed; fetching and reapplying the update (attempt $attempt/3)" >&2
  cleanup
done

echo "Failed to update GitHub Pages after three attempts" >&2
exit 1
