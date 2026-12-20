#!/usr/bin/env python3
from datetime import datetime
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET


TRACKED_BRANCHES = ("master", "v4.1.x")
ARTIFACT_PATH = Path("net/protyposis/projectm-unofficial/projectm-android")


def commit_version(ref, version, source_hash):
    if not re.fullmatch(r"[0-9a-f]{40}", source_hash):
        raise ValueError("Source hash must be a full lowercase Git SHA-1")
    if ref in TRACKED_BRANCHES and version == f"{ref}-SNAPSHOT":
        return f"{ref}-{source_hash}"
    return None


def needs_build(manifest_path, ref, source_hash):
    if commit_version(ref, f"{ref}-SNAPSHOT", source_hash) is None:
        raise ValueError(f"Untracked branch: {ref}")
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    heads = manifest.get("snapshot_heads")
    if manifest.get("format") != 1 or not isinstance(heads, dict):
        raise ValueError("Invalid build manifest")
    for branch, sha in heads.items():
        if branch not in TRACKED_BRANCHES or not isinstance(sha, str):
            raise ValueError("Invalid snapshot head in build manifest")
        commit_version(branch, f"{branch}-SNAPSHOT", sha)
    return heads.get(ref) != source_hash


def record(root, ref, version, source_hash, publisher_hash, published_at, action):
    root = Path(root)
    pinned = commit_version(ref, version, source_hash)
    if action not in ("new", "reuse", "replace"):
        raise ValueError(f"Invalid publication action: {action}")
    if not re.fullmatch(r"[0-9a-f]{40}", publisher_hash):
        raise ValueError("Publisher hash must be a full lowercase Git SHA-1")
    datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    if any(character in version for character in "\r\n"):
        raise ValueError("Invalid version")
    manifest_path = root / "builds.json"
    if not manifest_path.is_file():
        raise ValueError(f"Missing build manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != 1:
        raise ValueError("Invalid build manifest")

    branches = manifest.get("branches")
    heads = manifest.get("snapshot_heads")
    history = manifest.get("history")
    if not isinstance(branches, dict) or not isinstance(heads, dict) or not isinstance(history, list):
        raise ValueError("Invalid build manifest")
    if pinned:
        if not (root / ARTIFACT_PATH / pinned).is_dir():
            raise ValueError(f"Missing commit-specific publication: {pinned}")
        entries = branches.setdefault(ref, [])
        matching = [entry for entry in entries if entry["version"] == pinned]
        if action in ("reuse", "replace"):
            if len(matching) != 1 or matching[0]["hash"] != source_hash:
                raise ValueError(f"Cannot identify existing publication: {pinned}")
        if action == "replace":
            entries.remove(matching[0])
            entries.append(matching[0])
        elif not matching:
            entries.append({"hash": source_hash, "version": pinned})
        heads[ref] = source_hash
    entry = {
        "date": published_at, "subject": f"Publish {version}",
        "upstream_hash": source_hash, "publisher_hash": publisher_hash,
    }
    if pinned:
        entry["commit_version"] = pinned
    if action == "replace":
        entry["replaced"] = True
    history.insert(0, entry)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    render_history(root, manifest)


def render_history(root, manifest):
    history = manifest.get("history")
    if not isinstance(history, list):
        raise ValueError("Invalid build manifest history")
    available_builds = []
    unavailable_builds = []
    artifact = root / ARTIFACT_PATH
    seen_versions = set()
    replaced_versions = set()
    for item in history:
        match = re.fullmatch(r"Publish (?:projectM Android )?([A-Za-z0-9][A-Za-z0-9._+-]*)",
                             item["subject"])
        version = match.group(1) if match else None
        pinned = item.get("commit_version")
        available = bool(
            (pinned and pinned not in replaced_versions and (artifact / pinned).is_dir())
            or (version and version not in seen_versions and (artifact / version).is_dir())
        )
        if version:
            seen_versions.add(version)
        if pinned and item.get("replaced"):
            replaced_versions.add(pinned)
        details = []
        if "upstream_hash" in item:
            details.append(f"upstream `{item['upstream_hash']}`")
        if "publisher_hash" in item:
            details.append(f"publisher `{item['publisher_hash']}`")
        if "commit_version" in item:
            details.append(f"commit version `{item['commit_version']}`")
        if item.get("replaced"):
            details.append("replaced existing version")
        suffix = f" ({', '.join(details)})" if details else ""
        section = available_builds if available else unavailable_builds
        section.append(f"- {item['date']} - {html.escape(item['subject'])}{suffix}")
    lines = ["# Build and publication history", "", "## Available builds", ""]
    lines.extend(available_builds)
    lines.extend(["", "## No longer available", ""])
    lines.extend(unavailable_builds)
    (root / "BUILDS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def obsolete_snapshot_files(artifact, branch):
    snapshot = artifact / f"{branch}-SNAPSHOT"
    if not snapshot.exists():
        return []
    if not snapshot.is_dir() or snapshot.is_symlink():
        raise ValueError(f"Invalid snapshot directory: {snapshot}")
    metadata = ET.parse(snapshot / "maven-metadata.xml")
    entries = metadata.findall("./versioning/snapshotVersions/snapshotVersion")
    paths = {}
    value_pattern = re.compile(rf"{re.escape(branch)}-\d{{8}}\.\d{{6}}-\d+")
    for entry in entries:
        extension = entry.findtext("extension")
        classifier = entry.findtext("classifier") or ""
        value = entry.findtext("value") or ""
        if (extension, classifier) not in {
            ("module", ""), ("pom", ""), ("aar", "debug"), ("aar", "release")
        } or not value_pattern.fullmatch(value):
            raise ValueError(f"Invalid snapshot metadata for {branch}")
        name = f"projectm-android-{value}{'-' + classifier if classifier else ''}.{extension}"
        path = snapshot / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing snapshot artifact: {path}")
        if (extension, classifier) in paths:
            raise ValueError(f"Duplicate snapshot metadata for {branch}")
        paths[(extension, classifier)] = path
    if set(paths) != {("module", ""), ("pom", ""), ("aar", "debug"), ("aar", "release")}:
        raise ValueError(f"Incomplete snapshot metadata for {branch}")
    version = f"{branch}-SNAPSHOT"
    validate_publication(version, paths[("pom", "")], paths[("module", "")],
                         {variant: paths[("aar", variant)] for variant in ("debug", "release")})

    pattern = re.compile(
        rf"projectm-android-{re.escape(branch)}-\d{{8}}\.\d{{6}}-\d+"
        r"(?:-(?:debug|release))?\.(?:aar|pom|module)(?:\.(?:md5|sha1|sha256|sha512))?"
    )
    referenced = {path.name for path in paths.values()}
    obsolete = []
    for path in snapshot.iterdir():
        if pattern.fullmatch(path.name):
            base = re.sub(r"\.(?:md5|sha1|sha256|sha512)$", "", path.name)
            if base not in referenced:
                if not path.is_file() or path.is_symlink():
                    raise ValueError(f"Invalid snapshot artifact: {path}")
                obsolete.append(path)
    return obsolete


def write_metadata(metadata, metadata_path):
    metadata.write(metadata_path, encoding="utf-8", xml_declaration=True)
    metadata_bytes = metadata_path.read_bytes()
    for algorithm in ("md5", "sha1", "sha256", "sha512"):
        metadata_path.with_name(f"{metadata_path.name}.{algorithm}").write_text(
            hashlib.new(algorithm, metadata_bytes).hexdigest(), encoding="ascii"
        )


def verify_sha256(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Missing artifact: {path}")
    checksum = path.with_name(path.name + ".sha256")
    if not checksum.is_file() or checksum.is_symlink():
        raise ValueError(f"Missing checksum: {checksum}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if checksum.read_text(encoding="ascii").strip() != digest.hexdigest():
        raise ValueError(f"Checksum mismatch: {path}")
    return digest.hexdigest()


def validate_version(directory, version):
    prefix = f"projectm-android-{version}"
    validate_publication(version, directory / f"{prefix}.pom", directory / f"{prefix}.module", {
        variant: directory / f"{prefix}-{variant}.aar" for variant in ("debug", "release")
    })


def validate_publication(version, pom, module, artifact_paths):
    verify_sha256(pom)
    verify_sha256(module)
    if ET.parse(pom).findtext("{*}version") != version:
        raise ValueError(f"Wrong Maven POM version: {version}")
    data = json.loads(module.read_text(encoding="utf-8"))
    if data["component"]["version"] != version:
        raise ValueError(f"Wrong Gradle module version: {version}")
    found = set()
    digests = {}
    for variant in data["variants"]:
        build_type = variant["attributes"].get("com.android.build.api.attributes.BuildTypeAttr")
        if build_type not in ("debug", "release") or not variant.get("files"):
            raise ValueError(f"Invalid Gradle variant: {version}")
        for item in variant["files"]:
            name = f"projectm-android-{version}-{build_type}.aar"
            if item["name"] != name or item["url"] != name:
                raise ValueError(f"Unexpected Gradle artifact: {version}")
            path = artifact_paths[build_type]
            if name not in digests:
                digests[name] = verify_sha256(path)
            if item["sha256"] != digests[name] or item["size"] != path.stat().st_size:
                raise ValueError(f"Invalid Gradle artifact metadata: {path}")
        found.add(build_type)
    if found != {"debug", "release"}:
        raise ValueError(f"Missing Gradle variant: {version}")


def restore_release(root):
    root = Path(root)
    metadata_path = root / ARTIFACT_PATH / "maven-metadata.xml"
    previous = subprocess.run(
        ["git", "-C", str(root), "show", f"HEAD:{(ARTIFACT_PATH / 'maven-metadata.xml').as_posix()}"],
        check=True, capture_output=True,
    )
    previous_release = ET.fromstring(previous.stdout).findtext("./versioning/release")
    metadata = ET.parse(metadata_path)
    versioning = metadata.find("./versioning")
    if versioning is None:
        raise ValueError("Maven metadata has no versioning element")
    release = versioning.find("release")
    if previous_release:
        if previous_release not in [node.text for node in versioning.findall("./versions/version")]:
            raise ValueError("Previous Maven release is missing from metadata")
        if release is None:
            release = ET.SubElement(versioning, "release")
        release.text = previous_release
    elif release is not None:
        versioning.remove(release)
    write_metadata(metadata, metadata_path)


def retain(root):
    root = Path(root)
    manifest_path = root / "builds.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != 1 or not isinstance(manifest.get("branches"), dict):
        raise ValueError("Invalid build manifest")

    artifact = root / ARTIFACT_PATH
    metadata_path = artifact / "maven-metadata.xml"
    metadata = ET.parse(metadata_path)
    versions = metadata.find("./versioning/versions")
    if versions is None:
        raise ValueError("Maven metadata has no versions list")
    version_nodes = {node.text: node for node in versions.findall("version")}
    release = metadata.findtext("./versioning/release")
    remove = []
    seen = set()
    for branch, entries in manifest["branches"].items():
        if branch not in TRACKED_BRANCHES or not isinstance(entries, list):
            raise ValueError("Invalid branch in build manifest")
        for entry in entries:
            sha = entry["hash"]
            version = commit_version(branch, f"{branch}-SNAPSHOT", sha)
            path = artifact / version
            if entry["version"] != version or version in seen:
                raise ValueError("Invalid or duplicate version in build manifest")
            if not path.is_dir() or path.is_symlink() or version not in version_nodes:
                raise ValueError(f"Missing managed Maven version: {version}")
            validate_version(path, version)
            seen.add(version)
        remove.extend(entry["version"] for entry in entries[:-10])

    if release in remove:
        raise ValueError("Refusing to delete the Maven release version")
    obsolete = [
        path for branch in TRACKED_BRANCHES
        for path in obsolete_snapshot_files(artifact, branch)
    ]
    for version in remove:
        versions.remove(version_nodes[version])
    for branch, entries in manifest["branches"].items():
        manifest["branches"][branch] = entries[-10:]
    for version in remove:
        shutil.rmtree(artifact / version)
    for path in obsolete:
        path.unlink()
    write_metadata(metadata, metadata_path)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    render_history(root, manifest)


def main():
    match sys.argv[1:]:
        case ["version", ref, version, source]:
            print(commit_version(ref, version, source) or "")
        case ["retain", root]:
            retain(root)
        case ["record", root, ref, version, source, publisher, date, action]:
            record(root, ref, version, source, publisher, date, action)
        case ["restore-release", root]:
            restore_release(root)
        case ["needs-build", manifest, ref, source]:
            print(str(needs_build(manifest, ref, source)).lower())
        case _:
            raise SystemExit("Invalid maven_repository.py arguments")


if __name__ == "__main__":
    main()
