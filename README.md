# projectM Android Publisher

A shim repository for building and publishing Android AAR packages of the [projectM visualizer library](https://github.com/projectM-visualizer/projectm) native components.

## Overview

This repository acts as a packaging/publishing wrapper that:
- Uses upstream build logic
- Packages the libraries and headers into Android AAR format (debug and release builds for multiple ABIs)
- Publishes versioned artifacts to a GitHub Pages Maven repository

## Usage

See [documentation](https://protyposis.github.io/projectm-android-builds/) for instructions on how to include the published AAR in your Android projects via Gradle/Maven.

## Versioning

This publisher tracks projectM releases and publishes daily snapshots. Version mapping:

**Stable Releases:**
- projectM tag `v4.1.0` → Maven version `4.1.0`
- projectM tag `v4.1.0-rc1` → Maven version `4.1.0-rc1`
- Releases are built once per day if a new release is detected

**Branch builds:**
- `master` branch → `master-SNAPSHOT` (always the latest master build)
- `v4.1.x` branch → `v4.1.x-SNAPSHOT` (always the latest 4.1.x build)
- Each build also has a pinnable version, `<branch>-<full upstream commit SHA>`.
- The newest 10 commit-specific versions per branch are retained. Older versions stop resolving; tagged releases are retained.
- A rebuild refreshes the SNAPSHOT but does not replace an existing commit-specific version unless explicitly requested in a manual **Publish projectM Version** run. Replacing a pinned version can leave consumers with different cached artifacts.
- After migration, [builds.md](https://github.com/protyposis/projectm-android-builds/blob/gh-pages/builds.md) records publication history, including source hashes when known. History entries do not imply that old artifacts are still available.

Publishing replaces the `gh-pages` Git history after validating the staged repository. Before enabling the first live replacement, review the staging results and set the repository variable `PAGES_HISTORY_REWRITE_APPROVED` to `true`. GitHub may retain unreachable objects, and a backup branch such as `gh-pages-backup` keeps its history reachable until it is separately removed.

## Contributing

Contributions are welcome! Please see [CONTRIBUTING.md](.github/CONTRIBUTING.md) for guidelines.

## License

The projectM library is licensed under GNU LGPL v2.1. This publisher repository is provided as-is for packaging convenience.
