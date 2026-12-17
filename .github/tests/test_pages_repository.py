import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "pages_repository.py"


def create_snapshot(snapshot):
    value = "master-20240102.030405-2"
    entries = []
    files = []
    for variant in ("debug", "release"):
        data = variant.encode()
        name = f"projectm-android-master-SNAPSHOT-{variant}.aar"
        files.append({"name": name, "url": name, "size": len(data),
                      "sha256": hashlib.sha256(data).hexdigest()})
    module = json.dumps({
        "component": {"version": "master-SNAPSHOT"},
        "variants": [{"attributes": {"com.android.build.api.attributes.BuildTypeAttr": variant},
                      "files": [file]}
                     for variant, file in zip(("debug", "release"), files)],
    }).encode()
    for extension, classifier in (("module", ""), ("pom", ""),
                                   ("aar", "debug"), ("aar", "release")):
        filename = f"projectm-android-{value}{'-' + classifier if classifier else ''}.{extension}"
        data = (module if extension == "module" else
                b'<project xmlns="http://maven.apache.org/POM/4.0.0"><version>master-SNAPSHOT</version></project>'
                if extension == "pom" else classifier.encode())
        (snapshot / filename).write_bytes(data)
        (snapshot / f"{filename}.sha256").write_text(hashlib.sha256(data).hexdigest(), encoding="ascii")
        entries.append(
            "<snapshotVersion>"
            + (f"<classifier>{classifier}</classifier>" if classifier else "")
            + f"<extension>{extension}</extension><value>{value}</value>"
            + "</snapshotVersion>"
        )
    (snapshot / "maven-metadata.xml").write_text(
        "<metadata><versioning><snapshotVersions>"
        + "".join(entries)
        + "</snapshotVersions></versioning></metadata>", encoding="utf-8",
    )
    return value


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


class VersionTests(unittest.TestCase):
    def test_schedule_builds_changed_heads_even_after_long_outages(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "builds.json"
            previous, current = "a" * 40, "b" * 40
            manifest.write_text(json.dumps({
                "format": 1, "snapshot_heads": {"master": previous}, "branches": {}
            }), encoding="utf-8")
            for sha, expected in ((previous, "false"), (current, "true")):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "needs-build", str(manifest), "master", sha],
                    text=True, capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)


class RetentionTests(unittest.TestCase):
    def test_retains_ten_branch_builds_without_deleting_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact = root / "net/protyposis/projectm-unofficial/projectm-android"
            artifact.mkdir(parents=True)
            hashes = [f"{i:040x}" for i in range(11)]
            versions = [f"master-{sha}" for sha in hashes]
            for version in versions:
                create_version(artifact / version, version)
            for version in ("4.1.0", "master-SNAPSHOT"):
                (artifact / version).mkdir()
            create_snapshot(artifact / "master-SNAPSHOT")
            metadata = artifact / "maven-metadata.xml"
            metadata.write_text(
                "<metadata><versioning><release>4.1.0</release><versions>"
                + "".join(f"<version>{v}</version>" for v in versions + ["4.1.0", "master-SNAPSHOT"])
                + "</versions></versioning></metadata>",
                encoding="utf-8",
            )
            (root / "builds.json").write_text(json.dumps({
                "format": 1,
                "branches": {"master": [
                    {"hash": sha, "version": version}
                    for sha, version in zip(hashes, versions)
                ]},
            }), encoding="utf-8")
            reuse = subprocess.run(
                [sys.executable, str(SCRIPT), "ensure-reusable", str(root), "master", hashes[0]],
                text=True, capture_output=True,
            )
            self.assertEqual(reuse.returncode, 0, reuse.stderr)
            unknown = subprocess.run(
                [sys.executable, str(SCRIPT), "ensure-reusable", str(root), "master", "f" * 40],
                text=True, capture_output=True,
            )
            self.assertNotEqual(unknown.returncode, 0)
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
            self.assertTrue((artifact / "master-SNAPSHOT").exists())
            self.assertNotIn(versions[0], metadata.read_text(encoding="utf-8"))
            self.assertIn("<release>4.1.0</release>", metadata.read_text(encoding="utf-8"))

    def test_removes_old_snapshot_files_but_keeps_referenced_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact = root / "net/protyposis/projectm-unofficial/projectm-android"
            snapshot = artifact / "master-SNAPSHOT"
            snapshot.mkdir(parents=True)
            (artifact / "maven-metadata.xml").write_text(
                "<metadata><versioning><versions><version>master-SNAPSHOT</version>"
                "</versions></versioning></metadata>", encoding="utf-8",
            )
            (root / "builds.json").write_text('{"format": 1, "branches": {}}', encoding="utf-8")
            value = create_snapshot(snapshot)
            old = snapshot / "projectm-android-master-20240101.030405-1-debug.aar"
            old.write_bytes(b"old")
            current = snapshot / f"projectm-android-{value}-debug.aar"
            original = current.read_bytes()
            current.write_bytes(b"corrupt")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "retain", str(root)],
                text=True, capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(old.exists())
            current.write_bytes(original)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "retain", str(root)],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(old.exists())
            self.assertTrue((snapshot / f"projectm-android-{value}-debug.aar").exists())


class HistoryTests(unittest.TestCase):
    def test_existing_history_is_preserved_and_source_hash_recorded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "index.html").write_text("site", encoding="utf-8")
            env = dict(os.environ, GIT_AUTHOR_DATE="2020-01-02T03:04:05Z",
                       GIT_COMMITTER_DATE="2020-01-02T03:04:05Z")
            subprocess.run(["git", "-C", str(root), "add", "index.html"], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Test",
                            "-c", "user.email=test@example.com", "commit", "-qm",
                            "Publish earlier snapshot"], check=True, env=env)
            sha = "0123456789abcdef0123456789abcdef01234567"
            version = "master-" + sha
            artifact = root / "net/protyposis/projectm-unofficial/projectm-android"
            (artifact / version).mkdir(parents=True)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "record", str(root), "master",
                 "master-SNAPSHOT", sha, "f" * 40, "2024-01-02T03:04:05Z"],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            history = (root / "builds.md").read_text(encoding="utf-8")
            self.assertIn("2020-01-02", history)
            self.assertIn("Publish earlier snapshot", history)
            self.assertIn(sha, history)
            manifest = json.loads((root / "builds.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["branches"]["master"][0]["version"], version)
            self.assertEqual(manifest["snapshot_heads"]["master"], sha)
            newer = "a" * 40
            manifest["branches"]["master"].append({"hash": newer, "version": "master-" + newer})
            (root / "builds.json").write_text(json.dumps(manifest), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "record", str(root), "master",
                 "master-SNAPSHOT", sha, "f" * 40, "2024-01-03T03:04:05Z", "--replaced"],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((root / "builds.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["branches"]["master"][-1]["hash"], sha)

    def test_snapshot_publication_preserves_previous_maven_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            artifact = root / "net/protyposis/projectm-unofficial/projectm-android"
            artifact.mkdir(parents=True)
            metadata = artifact / "maven-metadata.xml"
            metadata.write_text(
                "<metadata><versioning><release>4.1.8</release><versions>"
                "<version>4.1.8</version></versions></versioning></metadata>",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Test",
                            "-c", "user.email=test@example.com", "commit", "-qm",
                            "Previous release"], check=True)
            metadata.write_text(
                "<metadata><versioning><release>master-abc</release><versions>"
                "<version>4.1.8</version><version>master-abc</version>"
                "</versions></versioning></metadata>", encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "restore-release", str(root)],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("<release>4.1.8</release>", metadata.read_text(encoding="utf-8"))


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
            self.assertEqual(len(parents), 1)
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
