#!/usr/bin/env bash
set -euo pipefail

site=$1
cd "${GITHUB_WORKSPACE:?}"
if [[ ! "${PROJECTM_VERSION:?}" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]]; then
  echo "Invalid Maven version" >&2
  exit 1
fi

script=.github/scripts/pages_repository.py
commit_version=$(python3 "$script" version "${PROJECTM_REF:?}" "$PROJECTM_VERSION" "${SOURCE_HASH:?}")
gradle_args=()
record_args=()
if [[ -n "$commit_version" ]]; then
  version_dir="$site/net/protyposis/projectm-unofficial/projectm-android/$commit_version"
  if [[ -L "$version_dir" ]]; then
    echo "Commit-specific version cannot be a symlink" >&2
    exit 1
  fi
  if [[ -e "$version_dir" && "${REPLACE_EXISTING:?}" != true ]]; then
    python3 "$script" ensure-reusable "$site" "$PROJECTM_REF" "$SOURCE_HASH"
    echo "Keeping existing commit-specific version $commit_version"
  else
    if [[ -e "$version_dir" ]]; then
      record_args+=(--replaced)
    fi
    gradle_args+=("-PPROJECTM_COMMIT_VERSION=$commit_version")
  fi
fi

./gradlew --stacktrace \
  :projectm-android:publishAllPublicationsToGitHubPagesRepository \
  "-PPROJECTM_VERSION=$PROJECTM_VERSION" \
  "-PghPagesRepoDir=$site" \
  "${gradle_args[@]}"

if [[ -n "$commit_version" ]]; then
  python3 "$script" restore-release "$site"
fi
python3 "$script" record "$site" "$PROJECTM_REF" "$PROJECTM_VERSION" \
  "$SOURCE_HASH" "${PUBLISHER_HASH:?}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${record_args[@]}"
python3 "$script" retain "$site"
