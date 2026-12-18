"""Fast, standard-library-only tests using synthetic database/media stand-ins.

The real native database/media round trip is covered separately by
test_docker_roundtrip.py, which requires local Docker images.
"""

from __future__ import annotations

import contextlib
import copy
import gzip
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stockroom_backup import FORMAT  # noqa: E402
from stockroom_backup import cli as cli_module  # noqa: E402
from stockroom_backup import native as native_module  # noqa: E402
from stockroom_backup.archive import (  # noqa: E402
    DB_MEMBER,
    DB_METADATA_MEMBER,
    MANIFEST,
    MEDIA_MEMBER,
    BundleError,
    expected_members,
    inspect_restore_target,
    normalize_manifest,
    prepare_output_destination,
    read_package,
    validate_native_database,
    validate_native_metadata,
    validate_archive_name,
    validate_native_media,
)
from stockroom_backup.cli import WARNING, main  # noqa: E402
from stockroom_backup.native import NativeError  # noqa: E402

POSIX = os.name == "posix"
CANARY = "SYNTHETIC_SECRET_CANARY_7f4c1a_NEVER_PRINT"


def _tar_bytes(members: list[tarfile.TarInfo | tuple[tarfile.TarInfo, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for item in members:
            if isinstance(item, tuple):
                info, payload = item
                archive.addfile(info, io.BytesIO(payload))
            else:
                archive.addfile(item)
    return buffer.getvalue()


class ArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="srb-unit-"))
        self.inputs = self.root / "synthetic-inputs"
        self.inputs.mkdir(mode=0o700)
        self.native = self.inputs / "native"
        self.native.mkdir(mode=0o700)
        self.db = self.native / "selected-native-db.dump.gz"
        self.db.write_bytes(
            gzip.compress(b"PGDMP synthetic native PostgreSQL custom-format dump\n", mtime=0)
        )
        self.metadata = Path(str(self.db) + ".metadata")
        self.metadata.write_text(
            json.dumps(
                {
                    "engine": "django.db.backends.postgresql",
                    "connector": "dbbackup.db.postgresql.PgDumpBinaryConnector",
                    "ivt_1_version": "synthetic-test",
                }
            ),
            encoding="utf-8",
        )
        self.media = self.native / "selected-native-media.tar.gz"
        media_member = tarfile.TarInfo("uploads/synthetic-photo.bin")
        media_payload = b"SYNTHETIC_MEDIA_BYTES_ONLY"
        media_member.size = len(media_payload)
        self.media.write_bytes(
            gzip.compress(_tar_bytes([(media_member, media_payload)]), mtime=0)
        )
        self.config_dir = self.inputs / "settings"
        self.config_dir.mkdir(mode=0o700)
        (self.config_dir / "config.yaml").write_text(
            "synthetic_setting: only-for-tests\n", encoding="utf-8"
        )
        (self.config_dir / "unlisted.txt").write_text(
            "do-not-capture-without-explicit-include\n", encoding="utf-8"
        )
        (self.config_dir / ".env").write_text(
            f"SYNTHETIC_SETTING=only-for-tests\nSYNTHETIC_SECRET={CANARY}\n",
            encoding="utf-8",
        )
        (self.config_dir / "app_secret_key.txt").write_text(
            CANARY + "_APP_SECRET\n", encoding="utf-8"
        )
        self.edge = self.inputs / "edge"
        (self.edge / "nested").mkdir(parents=True, mode=0o700)
        (self.edge / "Caddyfile").write_text(
            "synthetic.invalid { respond \"only-for-tests\" }\n", encoding="utf-8"
        )
        (self.edge / "nested" / "override.yml").write_text(
            "synthetic: deployment-only\n", encoding="utf-8"
        )
        self.includes = [
            "application=" + str(self.config_dir / "config.yaml"),
            "secret=" + str(self.config_dir / ".env"),
            "secret=" + str(self.config_dir / "app_secret_key.txt"),
            "deployment=" + str(self.edge),
        ]
        self.dummy_manage = self.inputs / "not-executed-by-archive-tests.py"
        self.dummy_manage.write_text("raise SystemExit(99)\n", encoding="utf-8")

    def tearDown(self) -> None:
        if POSIX:
            for current, directories, files in os.walk(self.root):
                for name in directories:
                    os.chmod(Path(current) / name, 0o700)
                for name in files:
                    os.chmod(Path(current) / name, 0o600)
            os.chmod(self.root, 0o700)
        shutil.rmtree(self.root)

    def run_cli(self, args: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def pack(self, output: Path) -> tuple[int, str, str]:
        args = [
            "--manage-py",
            str(self.dummy_manage),
            "pack",
            "--database",
            str(self.db),
            "--media",
            str(self.media),
            "--output",
            str(output),
        ]
        for include in self.includes:
            args += ["--include", include]
        return self.run_cli(args)

    def test_pack_integrity_manifest_whitelist_and_modes(self) -> None:
        output = self.root / "private-out" / "stockroom.tar"
        code, stdout, stderr = self.pack(output)
        self.assertEqual(code, 0, stderr)
        self.assertTrue(output.is_file())
        self.assertIn(WARNING, stderr)
        self.assertIn("NOT encrypted", stderr)
        # Synthetic canaries must never appear in CLI output.
        combined = stdout + stderr
        self.assertNotIn(CANARY, combined)
        self.assertNotIn("only-for-tests", combined)

        # Deliberately unencrypted: whitelisted plaintext is readable in the tar.
        raw = output.read_bytes()
        self.assertIn(CANARY.encode(), raw)
        with tarfile.open(output, "r:") as archive:
            names = archive.getnames()
            manifest_raw = archive.extractfile(MANIFEST).read()
        manifest = json.loads(manifest_raw)
        self.assertEqual(manifest["format"], FORMAT)
        self.assertEqual(manifest["encryption"], "none")
        self.assertEqual(names[0], MANIFEST)
        self.assertEqual(
            set(names[1:]),
            {
                DB_MEMBER,
                DB_METADATA_MEMBER,
                MEDIA_MEMBER,
                "configuration/application/config.yaml",
                "configuration/secret/.env",
                "configuration/secret/app_secret_key.txt",
                "configuration/deployment/edge/Caddyfile",
                "configuration/deployment/edge/nested/override.yml",
            },
        )
        self.assertNotIn(
            "configuration/application/settings/unlisted.txt", names
        )
        self.assertEqual(
            sorted((item["category"], item["path"]) for item in manifest["configuration"]),
            [
                ("application", "config.yaml"),
                ("deployment", "edge/Caddyfile"),
                ("deployment", "edge/nested/override.yml"),
                ("secret", ".env"),
                ("secret", "app_secret_key.txt"),
            ],
        )
        self.assertEqual(
            set(expected_members(normalize_manifest(manifest))),
            set(names[1:]),
        )
        if POSIX:
            self.assertEqual(stat.S_IMODE(output.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)

        staged = self.root / "verify-stage"
        staged.mkdir(mode=0o700)
        verified = read_package(output, staged)
        self.assertEqual(verified, manifest)
        self.assertEqual(
            (staged / "configuration" / "secret" / ".env").read_text(encoding="utf-8"),
            f"SYNTHETIC_SETTING=only-for-tests\nSYNTHETIC_SECRET={CANARY}\n",
        )
        self.assertEqual(
            (staged / MEDIA_MEMBER).read_bytes(), self.media.read_bytes()
        )
        if POSIX:
            for current, directories, files in os.walk(staged):
                for name in directories:
                    self.assertEqual(
                        stat.S_IMODE((Path(current) / name).stat().st_mode), 0o700
                    )
                for name in files:
                    self.assertEqual(
                        stat.S_IMODE((Path(current) / name).stat().st_mode), 0o600
                    )

    def test_existing_package_is_never_overwritten(self) -> None:
        output = self.root / "private-out" / "stockroom.tar"
        code, _, stderr = self.pack(output)
        self.assertEqual(code, 0, stderr)
        original = output.read_bytes()
        code, _, stderr = self.pack(output)
        self.assertEqual(code, 1)
        self.assertIn("refusing to overwrite", stderr)
        self.assertEqual(output.read_bytes(), original)

    def test_no_include_is_rejected(self) -> None:
        output = self.root / "private-out" / "empty.tar"
        code, _, stderr = self.run_cli(
            [
                "pack",
                "--database",
                str(self.db),
                "--media",
                str(self.media),
                "--output",
                str(output),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("explicit --include", stderr)
        self.assertFalse(output.exists())

    def test_web_accessible_output_is_refused(self) -> None:
        for relative in ("media/bundle.tar", "www/bundle.tar", "static/bundle.tar"):
            with self.subTest(relative=relative):
                code, _, stderr = self.pack(self.root / relative)
                self.assertEqual(code, 1)
                self.assertIn("Web-accessible", stderr)
                self.assertFalse((self.root / relative).exists())
        configured = self.root / "synthetic-served-root"
        configured.mkdir(mode=0o700)
        with mock.patch.dict(
            os.environ, {"INVENTREE_MEDIA_ROOT": str(configured)}, clear=False
        ):
            with self.assertRaisesRegex(BundleError, "configured InvenTree"):
                prepare_output_destination(configured / "private" / "bundle.tar")
        self.assertFalse(configured.joinpath("private").exists())

    @unittest.skipUnless(POSIX, "POSIX mode bits are verified in Linux containers")
    def test_existing_loose_parent_is_not_chmodded_or_used(self) -> None:
        loose = self.root / "shared"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        self.assertRaises(BundleError, prepare_output_destination, loose / "bundle.tar")
        self.assertEqual(stat.S_IMODE(loose.stat().st_mode), 0o755)

    def test_corruption_is_detected_before_target_writes(self) -> None:
        good = self.root / "private-out" / "good.tar"
        code, _, stderr = self.pack(good)
        self.assertEqual(code, 0, stderr)
        data = bytearray(good.read_bytes())
        needle = CANARY.encode()
        offset = data.find(needle)
        self.assertGreater(offset, 0)
        data[offset] ^= 0x01
        corrupt = self.root / "corrupt.tar"
        corrupt.write_bytes(data)
        target = self.root / "must-stay-absent"
        code, stdout, stderr = self.run_cli(
            [
                "--manage-py",
                str(self.dummy_manage),
                "restore",
                "--package",
                str(corrupt),
                "--target-database",
                "synthetic_target",
                "--target-dir",
                str(target),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("checksum mismatch", stderr)
        self.assertIn("NOT encrypted", stderr)
        self.assertFalse(target.exists())
        self.assertNotIn(CANARY, stdout + stderr)

    def test_archive_path_traversal_and_symlink_members_are_rejected(self) -> None:
        good = self.root / "private-out" / "good.tar"
        self.assertEqual(self.pack(good)[0], 0)
        with tarfile.open(good, "r:") as archive:
            manifest_bytes = archive.extractfile(MANIFEST).read()

        def manifest_info() -> tarfile.TarInfo:
            info = tarfile.TarInfo(MANIFEST)
            info.size = len(manifest_bytes)
            return info

        escaped_name = "../srb-escape-sentinel.txt"
        evil = self.root / "evil-traversal.tar"
        evil.write_bytes(
            _tar_bytes(
                [
                    (manifest_info(), manifest_bytes),
                    (self._info(escaped_name, b"escape"), b"escape"),
                ]
            )
        )
        target = self.root / "evil-target"
        code, _, stderr = self.run_cli(
            [
                "--manage-py",
                str(self.dummy_manage),
                "restore",
                "--package",
                str(evil),
                "--target-database",
                "synthetic_target",
                "--target-dir",
                str(target),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("traversal path", stderr)
        self.assertFalse(target.exists())
        self.assertFalse((self.root / "srb-escape-sentinel.txt").exists())

        link = tarfile.TarInfo(DB_MEMBER)
        link.type = tarfile.SYMTYPE
        link.linkname = "somewhere"
        linked = self.root / "evil-link.tar"
        linked.write_bytes(
            _tar_bytes([(manifest_info(), manifest_bytes), link])
        )
        stage = self.root / "evil-stage"
        stage.mkdir(mode=0o700)
        with self.assertRaisesRegex(BundleError, "non-regular"):
            read_package(linked, stage)
        self.assertFalse(stage.joinpath(*DB_MEMBER.split("/")).exists())

    @staticmethod
    def _info(name: str, payload: bytes) -> tarfile.TarInfo:
        info = tarfile.TarInfo(name)
        info.size = len(payload)
        return info

    def test_path_rules_cover_absolute_windows_and_manifest_traversal(self) -> None:
        for bad in (
            "",
            "/etc/passwd",
            "../escape",
            "a/../../escape",
            "a/./b",
            "a//b",
            "a\\b",
            "C:/Windows/x",
            "file:stream",
            "aux.txt",
            "dir/",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(BundleError):
                    validate_archive_name(bad)
        self.assertEqual(validate_archive_name("configuration/secret/.env"), "configuration/secret/.env")
        good = self.root / "private-out" / "good.tar"
        self.assertEqual(self.pack(good)[0], 0)
        stage = self.root / "manifest-stage"
        stage.mkdir(mode=0o700)
        manifest = read_package(good, stage)
        for bad_path in ("../escape", "/absolute", "a/../../escape", "nested\\escape", "CON"):
            broken = copy.deepcopy(manifest)
            broken["configuration"][0]["path"] = bad_path
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(BundleError):
                    normalize_manifest(broken)

    def test_malicious_native_media_archive_is_refused(self) -> None:
        for name in ("../outside.bin", "/absolute.bin", "a\\b.bin"):
            with self.subTest(name=name):
                bad = self.root / "bad-native-media.tar.gz"
                info = tarfile.TarInfo(name)
                info.size = 4
                archive = _tar_bytes([(info, b"data")])
                bad.write_bytes(gzip.compress(archive, mtime=0))
                with self.assertRaises(BundleError):
                    validate_native_media(bad)
        linked = self.root / "linked-native-media.tar.gz"
        info = tarfile.TarInfo("uploads/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        linked.write_bytes(gzip.compress(_tar_bytes([info]), mtime=0))
        with self.assertRaisesRegex(BundleError, "non-regular"):
            validate_native_media(linked)

    def test_native_dump_type_and_sidecar_connector_are_strict(self) -> None:
        # Gzip alone is not enough: pg_restore custom format starts with PGDMP.
        not_custom = self.root / "not-a-custom-dump.gz"
        not_custom.write_bytes(gzip.compress(b"-- plain SQL is not a PGDMP archive\n"))
        with self.assertRaisesRegex(BundleError, "PGDMP"):
            validate_native_database(not_custom)
        validate_native_database(self.db)
        baseline = json.loads(self.metadata.read_text(encoding="utf-8"))
        validate_native_metadata(self.metadata)
        for key, bad_value, expected in (
            ("connector", "evil.connector.OtherTarget", "connector"),
            ("engine", "django.db.backends.sqlite3", "engine"),
        ):
            with self.subTest(key=key):
                broken = copy.deepcopy(baseline)
                broken[key] = bad_value
                path = self.root / f"bad-{key}.metadata"
                path.write_text(json.dumps(broken), encoding="utf-8")
                with self.assertRaisesRegex(BundleError, expected):
                    validate_native_metadata(path)

    def test_native_restore_invokes_no_drop_and_local_storage_only(self) -> None:
        work = self.root / "native-flags-work"
        payload = self.root / "native-flags-payload"
        payload.mkdir(mode=0o700)
        completed = subprocess.CompletedProcess([], 0)
        with mock.patch.object(native_module.subprocess, "run", return_value=completed) as run:
            native_module.native_restore_database(self.dummy_manage, payload, work)
        args, kwargs = run.call_args
        command = args[0]
        self.assertIn("dbrestore", command)
        self.assertIn("--no-drop", command)
        self.assertIn("--uncompress", command)
        self.assertEqual(command[command.index("--database") + 1], "default")
        self.assertEqual(command[command.index("-I") + 1], str(payload / DB_MEMBER))
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        env = kwargs["env"]
        self.assertEqual(
            env["INVENTREE_BACKUP_STORAGE"], "django.core.files.storage.FileSystemStorage"
        )
        self.assertEqual(
            json.loads(env["INVENTREE_BACKUP_OPTIONS"])["location"],
            str(work / "runtime-backup"),
        )
        self.assertEqual(env["INVENTREE_STORAGE_TARGET"], "local")
        self.assertEqual(env["DJANGO_SETTINGS_MODULE"], "InvenTree.settings")
        connector_options = json.loads(env["INVENTREE_BACKUP_CONNECTOR_OPTIONS"])
        self.assertIs(connector_options["DROP"], False)
        self.assertIs(connector_options["IF_EXISTS"], False)
        self.assertEqual(env["INVENTREE_BACKUP_RESTORE_ALLOW_NEWER_VERSION"], "False")

    def test_nonempty_or_web_target_is_refused_without_touching_data(self) -> None:
        good = self.root / "private-out" / "good.tar"
        self.assertEqual(self.pack(good)[0], 0)
        occupied = self.root / "occupied-target"
        occupied.mkdir(mode=0o700)
        if POSIX:
            os.chmod(occupied, 0o700)
        marker = occupied / "keep-existing.txt"
        marker.write_text("synthetic-existing-data\n", encoding="utf-8")
        warning = self.run_cli(
            [
                "--manage-py",
                str(self.dummy_manage),
                "restore",
                "--package",
                str(good),
                "--target-database",
                "synthetic_target",
                "--target-dir",
                str(occupied),
            ]
        )
        self.assertEqual(warning[0], 1)
        self.assertIn("not empty", warning[2])
        self.assertEqual(sorted(p.name for p in occupied.iterdir()), ["keep-existing.txt"])
        self.assertEqual(marker.read_text(encoding="utf-8"), "synthetic-existing-data\n")
        with self.assertRaisesRegex(BundleError, "Web-accessible"):
            inspect_restore_target(self.root / "www" / "recover")
        with mock.patch.dict(
            os.environ, {"INVENTREE_MEDIA_ROOT": str(occupied)}, clear=False
        ):
            with self.assertRaisesRegex(BundleError, "configured InvenTree"):
                inspect_restore_target(occupied / "recover")

    def test_database_failure_reports_uncertain_database_without_auto_clearing(self) -> None:
        target = self.root / "mock-db-failure-target"
        failure = NativeError(
            "native 'dbrestore' failed with exit status 1; native output suppressed to avoid disclosing data"
        )
        with (
            mock.patch.object(cli_module, "find_manage_py", return_value=self.dummy_manage),
            mock.patch.object(cli_module, "read_package", return_value={"configuration": []}),
            mock.patch.object(cli_module, "validate_staged_payload"),
            mock.patch.object(cli_module, "database_is_empty"),
            mock.patch.object(cli_module, "native_restore_database", side_effect=failure),
            mock.patch.object(cli_module, "native_restore_media") as restore_media,
        ):
            code, stdout, stderr = self.run_cli(
                [
                    "--manage-py",
                    str(self.dummy_manage),
                    "restore",
                    "--package",
                    str(self.root / "mocked.tar"),
                    "--target-database",
                    "synthetic_target",
                    "--target-dir",
                    str(target),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("may contain partially imported data", stderr)
        self.assertIn("NOT automatically cleared", stderr)
        self.assertIn("private recovery directory were cleaned up", stderr)
        self.assertIn("NOT encrypted", stderr)
        self.assertFalse(target.exists())
        restore_media.assert_not_called()
        self.assertNotIn(CANARY, stdout + stderr)

    def test_media_failure_reports_database_already_restored_without_auto_clearing(self) -> None:
        target = self.root / "mock-media-failure-target"
        failure = NativeError(
            "native 'mediarestore' failed with exit status 1; native output suppressed to avoid disclosing data"
        )
        with (
            mock.patch.object(cli_module, "find_manage_py", return_value=self.dummy_manage),
            mock.patch.object(cli_module, "read_package", return_value={"configuration": []}),
            mock.patch.object(cli_module, "validate_staged_payload"),
            mock.patch.object(cli_module, "database_is_empty"),
            mock.patch.object(cli_module, "native_restore_database") as restore_database,
            mock.patch.object(cli_module, "native_restore_media", side_effect=failure),
            mock.patch.object(cli_module, "publish_configuration") as publish,
        ):
            code, stdout, stderr = self.run_cli(
                [
                    "--manage-py",
                    str(self.dummy_manage),
                    "restore",
                    "--package",
                    str(self.root / "mocked.tar"),
                    "--target-database",
                    "synthetic_target",
                    "--target-dir",
                    str(target),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("had already completed", stderr)
        self.assertIn("contains restored data", stderr)
        self.assertIn("NOT automatically cleared or rolled back", stderr)
        self.assertIn("private recovery directory were cleaned up", stderr)
        self.assertFalse(target.exists())
        restore_database.assert_called_once()
        publish.assert_not_called()
        self.assertNotIn(CANARY, stdout + stderr)

    def test_staging_cleanup_failure_never_masks_database_status_warning(self) -> None:
        target = self.root / "mock-cleanup-failure-target"
        work = self.root / "mock-restore-work"
        work.mkdir(mode=0o700)
        failure = NativeError(
            "native 'dbrestore' failed with exit status 1; native output suppressed to avoid disclosing data"
        )
        with (
            mock.patch.object(cli_module, "find_manage_py", return_value=self.dummy_manage),
            mock.patch.object(cli_module, "read_package", return_value={"configuration": []}),
            mock.patch.object(cli_module, "validate_staged_payload"),
            mock.patch.object(cli_module, "database_is_empty"),
            mock.patch.object(cli_module, "native_restore_database", side_effect=failure),
            mock.patch.object(cli_module, "_private_workdir", return_value=work),
            mock.patch.object(cli_module, "_cleanup_failed", return_value=True),
        ):
            code, stdout, stderr = self.run_cli(
                [
                    "--manage-py",
                    str(self.dummy_manage),
                    "restore",
                    "--package",
                    str(self.root / "mocked.tar"),
                    "--target-database",
                    "synthetic_target",
                    "--target-dir",
                    str(target),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("may contain partially imported data", stderr)
        self.assertIn("NOT automatically cleared", stderr)
        self.assertIn("Recovery directory status:", stderr)
        self.assertIn("deletion of the private staging directory was incomplete", stderr)
        self.assertNotIn(CANARY, stdout + stderr)


if __name__ == "__main__":
    unittest.main()
