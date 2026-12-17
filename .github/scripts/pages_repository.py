#!/usr/bin/env python3
import argparse
from datetime import datetime
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET


TRACKED_BRANCHES = ("master", "v4.1.x")
ARTIFACT_PATH = Path("net/protyposis/projectm-unofficial/projectm-android")


def commit_version(ref, version, source_hash):
    if not re.fullmatch(r"[0-9a-f]{40}", source_hash):
        raise ValueError("Source hash must be a full lowercase Git SHA-1")
    if ref in TRACKED_BRANCHES and version == f"{ref}-SNAPSHOT":
        return f"{ref}-{source_hash}"
    return None


def ensure_reusable(root, ref, source_hash):
    root = Path(root)
    version = commit_version(ref, f"{ref}-SNAPSHOT", source_hash)
    if version is None:
        raise ValueError(f"Untracked branch: {ref}")
    manifest = json.loads((root / "builds.json").read_text(encoding="utf-8"))
    if manifest.get("format") != 1:
        raise ValueError("Invalid build manifest")
    matches = [
        entry for entry in manifest["branches"].get(ref, [])
        if entry.get("version") == version and entry.get("hash") == source_hash
    ]
    if len(matches) != 1:
        raise ValueError(f"Cannot verify existing commit-specific version: {version}")
    validate_version(root / ARTIFACT_PATH / version, version)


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


def record(root, ref, version, source_hash, publisher_hash, published_at, replaced=False):
    root = Path(root)
    pinned = commit_version(ref, version, source_hash)
    if not re.fullmatch(r"[0-9a-f]{40}", publisher_hash):
        raise ValueError("Publisher hash must be a full lowercase Git SHA-1")
    datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    if any(character in version for character in "\r\n"):
        raise ValueError("Invalid version")
    manifest_path = root / "builds.json"
    history_path = root / "builds.md"
    if manifest_path.exists() != history_path.exists():
        raise ValueError("Build manifest and history must both exist or both be absent")
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("format") != 1:
            raise ValueError("Invalid build manifest")
        history = history_path.read_text(encoding="utf-8")
    else:
        manifest = {"format": 1, "branches": {}, "snapshot_heads": {}}
        log = subprocess.run(
            ["git", "-C", str(root), "-c", "i18n.logOutputEncoding=UTF-8",
             "log", "--reverse", "-z", "--format=%H%x00%cI%x00%s"],
            check=True, capture_output=True,
        ).stdout.decode("utf-8").split("\0")
        if log[-1] == "":
            log.pop()
        if not log or len(log) % 3:
            raise ValueError("Could not export complete Pages history")
        history = "# Build and publication history\n\n"
        for offset in range(0, len(log), 3):
            page_hash, date, subject = log[offset:offset + 3]
            history += f"- {date} - {html.escape(subject)} (Pages commit `{page_hash}`)\n"

    branches = manifest.get("branches")
    heads = manifest.get("snapshot_heads")
    if not isinstance(branches, dict) or not isinstance(heads, dict):
        raise ValueError("Invalid build manifest")
    if pinned:
        if not (root / ARTIFACT_PATH / pinned).is_dir():
            raise ValueError(f"Missing commit-specific publication: {pinned}")
        entries = branches.setdefault(ref, [])
        matching = [entry for entry in entries if entry["version"] == pinned]
        if replaced:
            if len(matching) != 1 or matching[0]["hash"] != source_hash:
                raise ValueError(f"Cannot identify replaced publication: {pinned}")
            entries.remove(matching[0])
            entries.append(matching[0])
        elif not matching:
            entries.append({"hash": source_hash, "version": pinned})
        heads[ref] = source_hash
    history += (
        f"- {published_at} - Publish {html.escape(version)}"
        f" (upstream `{source_hash}`, publisher `{publisher_hash}`"
        + (f", commit version `{pinned}`" if pinned else "")
        + (", replaced existing version" if replaced else "")
        + ")\n"
    )
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    history_path.write_text(history, encoding="utf-8")


def obsolete_snapshot_files(artifact, branch):
    snapshot = artifact / f"{branch}-SNAPSHOT"
    if not snapshot.exists():
        return []
    if not snapshot.is_dir() or snapshot.is_symlink():
        raise ValueError(f"Invalid snapshot directory: {snapshot}")
    metadata = ET.parse(snapshot / "maven-metadata.xml")
    entries = metadata.findall("./versioning/snapshotVersions/snapshotVersion")
    referenced = set()
    kinds = set()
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
        referenced.add(name)
        kinds.add((extension, classifier))
    if kinds != {("module", ""), ("pom", ""), ("aar", "debug"), ("aar", "release")}:
        raise ValueError(f"Incomplete snapshot metadata for {branch}")
    version = f"{branch}-SNAPSHOT"
    pom = paths[("pom", "")]
    module = paths[("module", "")]
    verify_sha256(pom)
    verify_sha256(module)
    if ET.parse(pom).findtext("{*}version") != version:
        raise ValueError(f"Wrong Maven POM version: {version}")
    validate_module(module, version, {variant: paths[("aar", variant)]
                                      for variant in ("debug", "release")})

    pattern = re.compile(
        rf"projectm-android-{re.escape(branch)}-\d{{8}}\.\d{{6}}-\d+"
        r"(?:-(?:debug|release))?\.(?:aar|pom|module)(?:\.(?:md5|sha1|sha256|sha512))?"
    )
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
    pom = directory / f"{prefix}.pom"
    module = directory / f"{prefix}.module"
    verify_sha256(pom)
    verify_sha256(module)
    if ET.parse(pom).findtext("{*}version") != version:
        raise ValueError(f"Wrong Maven POM version: {version}")
    validate_module(module, version, {
        variant: directory / f"{prefix}-{variant}.aar"
        for variant in ("debug", "release")
    })


def validate_module(module, version, artifact_paths):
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


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version")
    version.add_argument("ref")
    version.add_argument("version")
    version.add_argument("source_hash")
    retention = commands.add_parser("retain")
    retention.add_argument("root")
    recording = commands.add_parser("record")
    recording.add_argument("root")
    recording.add_argument("ref")
    recording.add_argument("version")
    recording.add_argument("source_hash")
    recording.add_argument("publisher_hash")
    recording.add_argument("published_at")
    recording.add_argument("--replaced", action="store_true")
    restoring = commands.add_parser("restore-release")
    restoring.add_argument("root")
    reuse = commands.add_parser("ensure-reusable")
    reuse.add_argument("root")
    reuse.add_argument("ref")
    reuse.add_argument("source_hash")
    check = commands.add_parser("needs-build")
    check.add_argument("manifest")
    check.add_argument("ref")
    check.add_argument("source_hash")
    args = parser.parse_args()

    if args.command == "version":
        print(commit_version(args.ref, args.version, args.source_hash) or "")
    elif args.command == "retain":
        retain(args.root)
    elif args.command == "record":
        record(args.root, args.ref, args.version, args.source_hash,
               args.publisher_hash, args.published_at, args.replaced)
    elif args.command == "restore-release":
        restore_release(args.root)
    elif args.command == "ensure-reusable":
        ensure_reusable(args.root, args.ref, args.source_hash)
    elif args.command == "needs-build":
        print(str(needs_build(args.manifest, args.ref, args.source_hash)).lower())


if __name__ == "__main__":
    main()
