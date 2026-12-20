import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "maven_repository.py"


def create_version(directory, version):
    directory.mkdir()
    files = []
    for variant in ("debug", "release"):
        name = f"projectm-android-{version}-{variant}.aar"
        data = variant.encode()
        (directory / name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        (directory / f"{name}.sha256").write_text(digest, encoding="ascii")
        files.append({"name": name, "url": name, "size": len(data), "sha256": digest})
    pom = f'<project xmlns="http://maven.apache.org/POM/4.0.0"><version>{version}</version></project>'.encode()
    module = json.dumps({
        "component": {"version": version},
        "variants": [{"attributes": {"com.android.build.api.attributes.BuildTypeAttr": variant},
                      "files": [file]}
                     for variant, file in zip(("debug", "release"), files)],
    }).encode()
    for extension, data in (("pom", pom), ("module", module)):
        name = f"projectm-android-{version}.{extension}"
        (directory / name).write_bytes(data)
        (directory / f"{name}.sha256").write_text(hashlib.sha256(data).hexdigest(), encoding="ascii")


def create_snapshot(artifact, branch):
    version = f"{branch}-SNAPSHOT"
    value = f"{branch}-20261217.000000-1"
    directory = artifact / version
    create_version(directory, version)
    for path in list(directory.iterdir()):
        path.rename(directory / path.name.replace(version, value))
    entries = [
        ("pom", ""), ("module", ""), ("aar", "debug"), ("aar", "release"),
    ]
    (directory / "maven-metadata.xml").write_text(
        "<metadata><versioning><snapshotVersions>"
        + "".join(
            f"<snapshotVersion><extension>{extension}</extension>"
            + (f"<classifier>{classifier}</classifier>" if classifier else "")
            + f"<value>{value}</value></snapshotVersion>"
            for extension, classifier in entries
        )
        + "</snapshotVersions></versioning></metadata>",
        encoding="utf-8",
    )


class RetentionTests(unittest.TestCase):
    def test_record_rejects_missing_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "BUILDS.md").write_text("# History\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "record", str(root), "v4.1.0", "4.1.0",
                 "a" * 40, "b" * 40, "2026-12-17T00:00:00Z", "new"],
                text=True, capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "builds.json").exists())

    def test_records_newest_publication_in_existing_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            history = root / "BUILDS.md"
            history.write_text("outdated", encoding="utf-8")
            old_entry = {"date": "2025-11-12T19:40:00+01:00", "subject": "Init gh-pages branch"}
            (root / "builds.json").write_text(json.dumps({
                "format": 1, "branches": {}, "snapshot_heads": {}, "history": [old_entry],
            }), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "record", str(root), "v4.1.0", "4.1.0",
                 "a" * 40, "b" * 40, "2026-12-17T00:00:00Z", "new"],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((root / "builds.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["history"]), 2)
            self.assertEqual(manifest["history"][1], old_entry)
            self.assertEqual(manifest["history"][0]["upstream_hash"], "a" * 40)
            self.assertEqual(manifest["history"][0]["publisher_hash"], "b" * 40)
            content = history.read_text(encoding="utf-8")
            self.assertNotIn("outdated", content)
            self.assertLess(content.index("Publish 4.1.0"), content.index("Init gh-pages branch"))
            self.assertIn("upstream `" + "a" * 40 + "`", content)
            self.assertIn("publisher `" + "b" * 40 + "`", content)

    def test_retains_ten_branch_builds_without_deleting_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "BUILDS.md").write_text("outdated", encoding="utf-8")
            artifact = root / "net/protyposis/projectm-unofficial/projectm-android"
            artifact.mkdir(parents=True)
            hashes = [f"{i:040x}" for i in range(11)]
            versions = [f"master-{sha}" for sha in hashes]
            for version in versions:
                create_version(artifact / version, version)
            (artifact / "4.1.0").mkdir()
            create_snapshot(artifact, "master")
            create_snapshot(artifact, "v4.1.x")
            metadata = artifact / "maven-metadata.xml"
            metadata.write_text(
                "<metadata><versioning><release>4.1.0</release><versions>"
                + "".join(f"<version>{v}</version>" for v in versions + ["4.1.0"])
                + "</versions></versioning></metadata>",
                encoding="utf-8",
            )
            (root / "builds.json").write_text(json.dumps({
                "format": 1,
                "branches": {"master": [
                    {"hash": sha, "version": version}
                    for sha, version in zip(hashes, versions)
                ]},
                "history": [
                    {"date": "2026-12-17", "subject": "Publish master-SNAPSHOT",
                     "commit_version": versions[-1]},
                    {"date": "2026-12-16T12:00", "subject": "Publish master-SNAPSHOT",
                     "commit_version": versions[-2], "replaced": True},
                    {"date": "2026-12-16", "subject": "Publish projectM Android master-SNAPSHOT"},
                    {"date": "2026-12-15", "subject": "Publish projectM Android v4.1.x-SNAPSHOT"},
                    {"date": "2026-12-14", "subject": "Publish projectM Android v4.1.x-SNAPSHOT"},
                    {"date": "2026-12-13T12:00", "subject": "Publish master-SNAPSHOT",
                     "commit_version": versions[-2]},
                    {"date": "2026-12-13", "subject": "Publish master-SNAPSHOT",
                     "commit_version": versions[0]},
                    {"date": "2026-12-12", "subject": "Publish projectM Android 4.1.0"},
                ],
            }), encoding="utf-8")
            missing = artifact / versions[-1] / f"projectm-android-{versions[-1]}-debug.aar"
            original = missing.read_bytes()
            missing.unlink()
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "retain", str(root)],
                text=True, capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((artifact / versions[0]).exists())
            missing.write_bytes(original)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "retain", str(root)],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((artifact / versions[0]).exists())
            self.assertTrue(all((artifact / v).exists() for v in versions[1:]))
            self.assertTrue((artifact / "4.1.0").exists())
            self.assertNotIn(versions[0], metadata.read_text(encoding="utf-8"))
            self.assertIn("<release>4.1.0</release>", metadata.read_text(encoding="utf-8"))
            content = (root / "BUILDS.md").read_text(encoding="utf-8")
            self.assertIn("## No longer available", content)
            available, gone = content.split("## No longer available")
            self.assertIn("## Available builds", available)
            for date in ("2026-12-17", "2026-12-16T12:00", "2026-12-15", "2026-12-12"):
                self.assertIn(date, available)
                self.assertNotIn(date, gone)
            for date in ("2026-12-16 -", "2026-12-14", "2026-12-13T12:00", "2026-12-13 -"):
                self.assertIn(date, gone)
                self.assertNotIn(date, available)

class DeploymentTests(unittest.TestCase):
    def test_conflicting_update_is_reapplied_before_history_replacement(self):
        bash = os.environ.get("TEST_BASH", "bash")
        deploy = SCRIPT.parent / "pages_deploy.sh"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            remote, source, actor = (root / name for name in ("remote.git", "source", "actor"))
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            subprocess.run(["git", "clone", "-q", str(remote), str(source)], check=True)
            subprocess.run(["git", "-C", str(source), "switch", "-qc", "gh-pages"], check=True)
            (source / "existing").write_text("initial", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "."], check=True)
            subprocess.run(["git", "-C", str(source), "-c", "user.name=Test",
                            "-c", "user.email=test@example.com", "commit", "-qm", "Initial"], check=True)
            initial = subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
            ).strip()
            subprocess.run(["git", "-C", str(source), "push", "-q", "origin", "gh-pages"], check=True)
            subprocess.run(["git", "clone", "-q", "-b", "gh-pages", str(remote), str(actor)], check=True)
            callback = root / "callback.sh"
            callback.write_text(
                'set -eu\n'
                'if [ ! -f "$COUNTER" ]; then\n'
                '  touch "$COUNTER"\n'
                '  echo concurrent > "$ACTOR/index.html"\n'
                '  git -C "$ACTOR" add index.html\n'
                '  git -C "$ACTOR" -c user.name=Test -c user.email=test@example.com commit -qm concurrent\n'
                '  git -C "$ACTOR" push -q origin gh-pages\n'
                'fi\n'
                'echo published > "$1/artifact"\n', encoding="utf-8",
            )
            env = dict(os.environ, ACTOR=str(actor), COUNTER=str(root / "counter"),
                       RUNNER_TEMP=str(root), GIT_AUTHOR_NAME="Test",
                       GIT_AUTHOR_EMAIL="test@example.com", GIT_COMMITTER_NAME="Test",
                       GIT_COMMITTER_EMAIL="test@example.com")
            result = subprocess.run(
                [bash, str(deploy), str(source), "publish", "false", bash, str(callback)],
                text=True, capture_output=True, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for name, value in (("index.html", "concurrent"), ("artifact", "published")):
                content = subprocess.check_output(
                    ["git", "--git-dir", str(remote), "show", f"gh-pages:{name}"], text=True
                )
                self.assertEqual(content.strip(), value)
            parents = subprocess.check_output(
                ["git", "--git-dir", str(remote), "rev-list", "--parents", "-n", "1", "gh-pages"],
                text=True,
            ).split()
            self.assertEqual(len(parents), 2)
            self.assertEqual(parents[1], initial)
            before = parents[0]
            result = subprocess.run(
                [bash, str(deploy), str(source), "publish", "true", bash, str(callback)],
                text=True, capture_output=True, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            after = subprocess.check_output(
                ["git", "--git-dir", str(remote), "rev-parse", "gh-pages"], text=True
            ).strip()
            self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
