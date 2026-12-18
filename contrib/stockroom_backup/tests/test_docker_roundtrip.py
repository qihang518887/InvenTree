#!/usr/bin/env python3
"""Isolated end-to-end test with real PostgreSQL and InvenTree native backup.

Run from anywhere with the already-installed local Docker images:

    python InvenTree/contrib/stockroom_backup/tests/test_docker_roundtrip.py

Only synthetic data is created.  Every container, network and named volume is
newly created with this run's random prefix and removed in ``finally``.
Existing Docker resources, service data, ``.env`` files and real keys are never
mounted or read.  No image is pulled, built, installed or published.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE_ROOT = HERE.parent
REPO_ROOT = HERE.parents[2]
BACKEND_SOURCE = REPO_ROOT / "src" / "backend"
APP_IMAGE = "inventree-stockroom-local:dev"
DB_IMAGE = "postgres:17"
CONTAINER_CLI = "/opt/stockroom_backup/stockroom_backup/cli.py"
DB_USER = "srb_synthetic"
SRC_DB = "inventree_srb_src"
TARGET_DB = "inventree_srb_target"
PACKED_DB = "inventree_srb_packed"
GUARD_DB = "inventree_srb_guard"
VIEW_DB = "inventree_srb_view_only"
SCHEMA_DB = "inventree_srb_other_schema"


class DockerTestFailure(AssertionError):
    pass


class RoundTrip:
    def __init__(self) -> None:
        self.token = uuid.uuid4().hex[:10]
        self.prefix = f"srb-it-{self.token}-"
        self.label = f"stockroom-backup-test={self.token}"
        self.db_password = secrets.token_hex(18)
        self.containers: list[str] = []
        self.volumes: list[str] = []
        self.networks: list[str] = []
        self.redactions: list[str] = [self.db_password]
        self.runroot = Path(tempfile.mkdtemp(prefix="srb-it-"))
        self.uid = secrets.token_hex(4)
        self.group_marker = f"srb-group-{self.token}"
        self.category_marker = f"srb-category-{self.token}"
        self.guard_value = f"synthetic-guard-{self.token}"
        self.escape_name = f"srb-escape-{self.token}.txt"
        self.runtime_secret = b""
        self.expected_config: dict[str, bytes] = {}
        self.expected_media: dict[str, bytes] = {}
        self.stage = "preflight"
        self.passed: list[str] = []

    # ------------------------------------------------------------------ utils
    def redact(self, value: str) -> str:
        for item in sorted(self.redactions, key=len, reverse=True):
            if item:
                value = value.replace(item, "[redacted-synthetic]")
        return value

    def docker(
        self,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        timeout: int = 180,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        try:
            result = subprocess.run(
                ["docker", *args],
                input=input_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise DockerTestFailure(f"[{self.stage}] docker command timed out after {timeout}s") from None
        if check and result.returncode != 0:
            err = self.redact(result.stderr.decode("utf-8", "replace"))
            raise DockerTestFailure(
                f"[{self.stage}] docker command failed (exit {result.returncode}): {err[-3000:]}"
            )
        return result

    def exec_in(
        self,
        container: str,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: int = 180,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        args = ["exec"]
        for key, value in (env or {}).items():
            # Only non-secret overrides (database name) are passed this way.
            args += ["-e", f"{key}={value}"]
        args += [container, *command]
        return self.docker(args, timeout=timeout, check=check)

    @staticmethod
    def text(data: bytes) -> str:
        return data.decode("utf-8", "replace").strip()

    def note(self, message: str) -> None:
        self.stage = message
        print(f"[srb-it] {message}", flush=True)

    def passed_step(self, message: str) -> None:
        self.passed.append(message)
        print(f"PASS {message}", flush=True)

    def source_app(self) -> str:
        return self.prefix + "app-src"

    def target_app(self) -> str:
        return self.prefix + "app-target"

    def pg_source(self) -> str:
        return self.prefix + "pg-src"

    def pg_target(self) -> str:
        return self.prefix + "pg-target"

    # ----------------------------------------------------------- setup inputs
    def write_synthetic_inputs(self) -> None:
        self.inputs = self.runroot / "inputs"
        self.inputs.mkdir(mode=0o700)
        self.canary_env = "SYNTHETIC_SECRET_" + secrets.token_hex(12)
        self.canary_config = "SYNTHETIC_CONFIG_" + secrets.token_hex(11)
        self.canary_oidc = "SYNTHETIC_OIDC_" + secrets.token_hex(13)
        self.redactions += [
            self.canary_env,
            self.canary_config,
            self.canary_oidc,
        ]
        self.expected_config = {
            "configuration/application/config.yaml": (
                f"synthetic_setting: only-for-tests\nsynthetic_canary: {self.canary_config}\n"
            ).encode(),
            "configuration/secret/.env": (
                f"SYNTHETIC_DEPLOYMENT_ONLY=1\nSYNTHETIC_SECRET={self.canary_env}\n"
            ).encode(),
            "configuration/secret/oidc.pem": (
                "-----BEGIN SYNTHETIC PRIVATE KEY-----\n"
                f"{self.canary_oidc}\n"
                "-----END SYNTHETIC PRIVATE KEY-----\n"
            ).encode(),
            "configuration/deployment/edge/Caddyfile": (
                f"synthetic.invalid {{\n respond \"{self.canary_config}\";\n}}\n"
            ).encode(),
            "configuration/deployment/edge/nested/override.yaml": (
                "services:\n  synthetic-only-for-tests: {}\n"
            ).encode(),
        }
        for relative, payload in self.expected_config.items():
            # Archive prefix is not the on-disk layout of the inputs.
            if relative.startswith("configuration/application/"):
                source = self.inputs / relative.removeprefix("configuration/application/")
            elif relative.startswith("configuration/secret/"):
                source = self.inputs / relative.removeprefix("configuration/secret/")
            elif relative.startswith("configuration/deployment/edge/"):
                source = self.inputs / relative.removeprefix("configuration/deployment/")
            else:
                raise AssertionError("unexpected synthetic path")
            source.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            source.write_bytes(payload)
        # This sibling is deliberately not passed to --include.
        (self.inputs / "unlisted-synthetic.txt").write_text(
            "must-not-be-collected\n", encoding="utf-8"
        )
        self.media_seed = self.runroot / ("media-seed-" + self.uid)
        (self.media_seed / "nested").mkdir(mode=0o700, parents=True)
        seed_files = {
            "synthetic-attachment.txt": (
                f"synthetic media text {self.token}\n"
            ).encode(),
            "nested/photo sample.bin": bytes(range(256)) * 17,
            "nested/合成媒体样本.bin": base64.b64decode(
                "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
            )
            + secrets.token_bytes(2048),
        }
        for relative, payload in seed_files.items():
            path = self.media_seed / relative
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(payload)
            self.expected_media[
                f"media/{self.media_seed.name}/{relative}"
            ] = payload

    def check_images_present(self) -> None:
        for image in (APP_IMAGE, DB_IMAGE):
            result = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{.Id}}", image],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if result.returncode != 0:
                raise DockerTestFailure(
                    f"required local image is absent: {image} (this test never pulls)"
                )

    # ------------------------------------------------------------ containers
    def app_env_args(self, db_name: str, host_alias: str) -> list[str]:
        values = {
            "INVENTREE_DOCKER": "true",
            "INVENTREE_DEBUG": "False",
            "INVENTREE_SITE_URL": "http://127.0.0.1:8000",
            "INVENTREE_ALLOWED_HOSTS": "*",
            "INVENTREE_STOCKROOM": "True",
            "INVENTREE_PLUGINS_ENABLED": "False",
            "INVENTREE_DB_ENGINE": "postgresql",
            "INVENTREE_DB_NAME": db_name,
            "INVENTREE_DB_USER": DB_USER,
            "INVENTREE_DB_PASSWORD": self.db_password,
            "INVENTREE_DB_HOST": host_alias,
            "INVENTREE_DB_PORT": "5432",
            "INVENTREE_DB_TIMEOUT": "10",
            "INVENTREE_BACKGROUND_WORKERS": "1",
            "INVENTREE_AUTO_UPDATE": "False",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        args: list[str] = []
        for key, value in values.items():
            args += ["-e", f"{key}={value}"]
        return args

    def create_postgres(self, name: str, alias: str, volume: str, db_name: str) -> None:
        self.containers.append(name)
        self.docker(
            [
                "run",
                "-d",
                "--pull",
                "never",
                "--name",
                name,
                "--hostname",
                alias,
                "--label",
                self.label,
                "--network",
                self.networks[0],
                "--network-alias",
                alias,
                "-e",
                f"POSTGRES_USER={DB_USER}",
                "-e",
                f"POSTGRES_PASSWORD={self.db_password}",
                "-e",
                f"POSTGRES_DB={db_name}",
                "-v",
                f"{volume}:/var/lib/postgresql/data",
                DB_IMAGE,
            ],
            timeout=120,
        )
        self.wait_postgres(name, db_name)

    def wait_postgres(self, container: str, db_name: str) -> None:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            result = self.exec_in(
                container,
                [
                    "psql",
                    "-U",
                    DB_USER,
                    "-d",
                    db_name,
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-Atc",
                    "SELECT 1",
                ],
                check=False,
                timeout=15,
            )
            if result.returncode == 0 and result.stdout.strip() == b"1":
                return
            time.sleep(0.7)
        raise DockerTestFailure(f"[{self.stage}] isolated Postgres did not become ready")

    def create_app(
        self, name: str, db_name: str, alias: str, volume: str, *, with_inputs: bool
    ) -> None:
        self.containers.append(name)
        args = [
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            name,
            "--label",
            self.label,
            "--network",
            self.networks[0],
            "--entrypoint",
            "/bin/bash",
            "-v",
            f"{BACKEND_SOURCE}:/home/inventree/src/backend:ro",
            "-v",
            f"{MODULE_ROOT}:/opt/stockroom_backup:ro",
            "-v",
            f"{volume}:/home/inventree/data",
            *self.app_env_args(db_name, alias),
        ]
        if with_inputs:
            args += [
                "-v",
                f"{self.inputs}:/opt/srb-inputs:ro",
                "-v",
                f"{self.artifacts_volume}:/artifacts",
            ]
        else:
            args += [
                "-v",
                f"{self.artifacts_volume}:/artifacts:ro",
                "-v",
                f"{self.restored_volume}:/restore",
            ]
        args += [APP_IMAGE, "-c", "sleep infinity"]
        self.docker(args, timeout=120)
        if not self.path_exists(name, "/home/inventree/src/backend/InvenTree/manage.py"):
            raise DockerTestFailure(f"[{self.stage}] read-only backend source mount missing")
        if not self.path_exists(name, CONTAINER_CLI):
            raise DockerTestFailure(f"[{self.stage}] read-only CLI mount missing")

    # --------------------------------------------------------------- helpers
    def path_exists(self, container: str, path: str) -> bool:
        result = self.exec_in(
            container,
            ["python", "-c", "import os,sys; sys.exit(0 if os.path.lexists(sys.argv[1]) else 1)", path],
            check=False,
            timeout=30,
        )
        return result.returncode == 0

    def read_file(self, container: str, path: str) -> bytes:
        return self.exec_in(container, ["cat", path], timeout=60).stdout

    def manage(self, container: str, args: list[str], *, env=None, timeout=180):
        return self.exec_in(
            container,
            [
                "python",
                "/home/inventree/src/backend/InvenTree/manage.py",
                *args,
            ],
            env=env,
            timeout=timeout,
            check=False,
        )

    def require_manage_success(self, result, label: str) -> None:
        if result.returncode != 0:
            err = self.redact(result.stderr.decode("utf-8", "replace")[-4000:])
            raise DockerTestFailure(
                f"[{self.stage}] {label} failed (exit {result.returncode}): {err}"
            )

    def psql(self, db_name: str, sql: str) -> str:
        result = self.exec_in(
            self.pg_target(),
            [
                "psql",
                "-U",
                DB_USER,
                "-d",
                db_name,
                "-v",
                "ON_ERROR_STOP=1",
                "-Atc",
                sql,
            ],
            timeout=60,
        )
        return self.text(result.stdout)

    def public_table_count(self, db_name: str) -> int:
        value = self.psql(
            db_name,
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'",
        )
        return int(value)

    def cli(self, container: str, args: list[str], *, env=None, check=True, timeout=300):
        child_env = dict(env or {})
        child_env["PYTHONPATH"] = "/opt/stockroom_backup"
        return self.exec_in(
            container,
            ["python", "-m", "stockroom_backup", *args],
            env=child_env,
            check=check,
            timeout=timeout,
        )

    def assert_cli_refused(self, result, expected: str, label: str) -> str:
        if result.returncode == 0:
            raise DockerTestFailure(f"[{self.stage}] {label}: expected refusal but CLI succeeded")
        combined = self.text(result.stdout) + "\n" + self.text(result.stderr)
        if "NOT encrypted" not in combined:
            raise DockerTestFailure(f"[{self.stage}] {label}: missing unencrypted warning")
        if expected not in combined:
            raise DockerTestFailure(
                f"[{self.stage}] {label}: expected message absent: {self.redact(combined)[-1500:]}"
            )
        self.assert_no_canary(combined, label + " CLI output")
        return combined

    def assert_no_canary(self, value: str, label: str) -> None:
        for canary in [self.canary_env, self.canary_config, self.canary_oidc]:
            if canary in value:
                raise DockerTestFailure(f"[{self.stage}] synthetic secret canary leaked into {label}")
        if self.runtime_secret and self.runtime_secret.decode("utf-8", "ignore").strip() in value:
            raise DockerTestFailure(f"[{self.stage}] generated synthetic secret leaked into {label}")

    def temp_dirs(self, container: str) -> list[str]:
        result = self.exec_in(
            container,
            [
                "python",
                "-c",
                "import glob,json; print(json.dumps(glob.glob('/tmp/stockroom-backup-*')))",
            ],
            check=False,
            timeout=30,
        )
        if result.returncode != 0:
            return ["<probe failed>"]
        return json.loads(self.text(result.stdout))

    # --------------------------------------------------------------- checks
    def inspect_package(self, path: Path, label: str) -> None:
        self.stage = f"inspect {label} package format and whitelist"
        with tarfile.open(path, "r:") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            if names[0] != "manifest.json" or len(names) < 3:
                raise DockerTestFailure(f"[{self.stage}] unexpected member layout")
            if len(set(names)) != len(names):
                raise DockerTestFailure(f"[{self.stage}] duplicate archive members")
            for member in members:
                if not member.isreg():
                    raise DockerTestFailure(f"[{self.stage}] non-regular archive member")
                if member.mode & 0o777 != 0o600:
                    raise DockerTestFailure(f"[{self.stage}] archive member mode is not 0600")
            manifest = json.loads(archive.extractfile("manifest.json").read())
            if manifest["format"] != "stockroom-backup/1" or manifest["encryption"] != "none":
                raise DockerTestFailure(f"[{self.stage}] unexpected format/encryption marker")
            expected_names = {
                "manifest.json",
                "native/database/database.dump.gz",
                "native/database/database.dump.gz.metadata",
                "native/media/media.tar.gz",
                *self.expected_config,
                "configuration/secret/secret_key.txt",
            }
            if set(names) != expected_names:
                raise DockerTestFailure(
                    f"[{self.stage}] unexpected members: {sorted(set(names) ^ expected_names)}"
                )
            for item in manifest["configuration"]:
                member = f"configuration/{item['category']}/{item['path']}"
                data = archive.extractfile(member).read()
                if hashlib.sha256(data).hexdigest() != item["sha256"] or len(data) != item["size"]:
                    raise DockerTestFailure(f"[{self.stage}] manifest digest mismatch")
                expected_payload = (
                    self.runtime_secret
                    if member == "configuration/secret/secret_key.txt"
                    else self.expected_config[member]
                )
                if data != expected_payload:
                    raise DockerTestFailure(f"[{self.stage}] restored input bytes differ for {member}")
            for key in ("database", "database_metadata", "media"):
                item = manifest["native"][key]
                data = archive.extractfile(item["member"]).read()
                if hashlib.sha256(data).hexdigest() != item["sha256"] or len(data) != item["size"]:
                    raise DockerTestFailure(f"[{self.stage}] native digest mismatch")
            # Deliberately unencrypted: synthetic whitelisted plaintext is in the tar.
            raw = path.read_bytes()
            if self.canary_env.encode() not in raw:
                raise DockerTestFailure(f"[{self.stage}] package should be plaintext tar")
            with tarfile.open(fileobj=io.BytesIO(archive.extractfile("native/media/media.tar.gz").read()), mode="r:gz"):
                pass

    def read_restored_tree(self, container: str, root: str) -> dict[str, tuple[str, int, bytes]]:
        code = (
            "import os,stat,json,sys\n"
            "root=sys.argv[1]; out={}\n"
            "for cur,dirs,files in os.walk(root,followlinks=False):\n"
            "    st=os.lstat(cur); out[os.path.relpath(cur,root)]=[('dir' if stat.S_ISDIR(st.st_mode) else 'other'),stat.S_IMODE(st.st_mode),'']\n"
            "    for name in dirs:\n"
            "        p=os.path.join(cur,name); st=os.lstat(p); out[os.path.relpath(p,root)]=[('dir' if stat.S_ISDIR(st.st_mode) else 'other'),stat.S_IMODE(st.st_mode),'']\n"
            "    for name in files:\n"
            "        p=os.path.join(cur,name); st=os.lstat(p); out[os.path.relpath(p,root)]=[('file' if stat.S_ISREG(st.st_mode) else 'other'),stat.S_IMODE(st.st_mode),p]\n"
            "print(json.dumps(out))\n"
        )
        raw = self.exec_in(
            container, ["python", "-c", code, root], timeout=60
        ).stdout
        listing = json.loads(raw)
        result: dict[str, tuple[str, int, bytes]] = {}
        for rel, (kind, mode, path) in listing.items():
            payload = self.exec_in(container, ["cat", path], timeout=60).stdout if kind == "file" else b""
            result[rel] = (kind, mode, payload)
        return result

    def check_restored(self, container: str, root: str, db_name: str) -> None:
        self.stage = f"verify restored filesystem {root} and database {db_name}"
        tree = self.read_restored_tree(container, root)
        if tree.get(".", (None, None, b""))[:2] != ("dir", 0o700):
            raise DockerTestFailure(f"[{self.stage}] recovery root is not a real 0700 directory")
        for rel, (kind, mode, payload) in tree.items():
            if kind == "dir":
                if mode != 0o700:
                    raise DockerTestFailure(f"[{self.stage}] restored directory mode != 0700: {rel}")
            elif kind == "file":
                if mode != 0o600:
                    raise DockerTestFailure(f"[{self.stage}] restored file mode != 0600: {rel}")
            else:
                raise DockerTestFailure(f"[{self.stage}] restored link/special entry found: {rel}")
        expected_files = {
            **self.expected_config,
            "configuration/secret/secret_key.txt": self.runtime_secret,
            **self.expected_media,
        }
        actual_files = {rel: payload for rel, (kind, _, payload) in tree.items() if kind == "file"}
        if set(actual_files) != set(expected_files):
            raise DockerTestFailure(
                f"[{self.stage}] restored file set differs: {sorted(set(actual_files) ^ set(expected_files))}"
            )
        for rel, expected in expected_files.items():
            if actual_files[rel] != expected:
                raise DockerTestFailure(f"[{self.stage}] restored bytes differ: {rel}")
        if self.public_table_count(db_name) < 50:
            raise DockerTestFailure(f"[{self.stage}] restored DB has unexpectedly few tables")
        group = self.psql(
            db_name, f"SELECT name FROM auth_group WHERE name = '{self.group_marker}'"
        )
        category = self.psql(
            db_name,
            f"SELECT name FROM part_partcategory WHERE name = '{self.category_marker}'",
        )
        if group != self.group_marker or category != self.category_marker:
            raise DockerTestFailure(f"[{self.stage}] ORM marker rows missing after restore")

    # ----------------------------------------------------------------- test
    def run(self) -> None:
        self.note("prepare synthetic inputs and isolated resources")
        self.write_synthetic_inputs()
        self.check_images_present()
        self.network = self.prefix + "net"
        self.pg_src_volume = self.prefix + "pg-src"
        self.pg_target_volume = self.prefix + "pg-target"
        self.artifacts_volume = self.prefix + "app-artifacts"
        self.restored_volume = self.prefix + "app-restored"
        # App runtime data volumes are separate from PostgreSQL and restore outputs.
        self.src_data_volume = self.prefix + "app-src-data"
        self.target_data_volume = self.prefix + "app-target-data"
        all_volumes = [
            self.pg_src_volume,
            self.pg_target_volume,
            self.artifacts_volume,
            self.restored_volume,
            self.src_data_volume,
            self.target_data_volume,
        ]
        self.networks.append(self.network)
        self.docker(
            [
                "network",
                "create",
                "--driver",
                "bridge",
                "--internal",
                "--label",
                self.label,
                self.network,
            ]
        )
        for volume in all_volumes:
            self.docker(["volume", "create", "--label", self.label, volume])
        self.volumes = list(all_volumes)

        pg_src = self.pg_source()
        pg_target = self.pg_target()
        src_app = self.source_app()
        target_app = self.target_app()
        self.create_postgres(pg_src, "db-src", self.pg_src_volume, SRC_DB)
        self.create_postgres(pg_target, "db-target", self.pg_target_volume, "postgres")
        self.psql("postgres", f"CREATE DATABASE {TARGET_DB}")
        self.psql("postgres", f"CREATE DATABASE {PACKED_DB}")
        self.psql("postgres", f"CREATE DATABASE {GUARD_DB}")
        self.psql("postgres", f"CREATE DATABASE {VIEW_DB}")
        self.psql("postgres", f"CREATE DATABASE {SCHEMA_DB}")
        self.psql(
            GUARD_DB,
            f"CREATE TABLE srb_guard_marker (value text); INSERT INTO srb_guard_marker VALUES ('{self.guard_value}')",
        )
        self.psql(
            VIEW_DB,
            f"CREATE VIEW srb_view_only_marker AS SELECT '{self.guard_value}'::text AS value",
        )
        self.psql(
            SCHEMA_DB,
            "CREATE SCHEMA srb_private; "
            "CREATE TABLE srb_private.hidden_marker (value text); "
            f"INSERT INTO srb_private.hidden_marker VALUES ('{self.guard_value}')",
        )
        self.create_app(
            src_app, SRC_DB, "db-src", self.src_data_volume, with_inputs=True
        )
        self.create_app(
            target_app, TARGET_DB, "db-target", self.target_data_volume, with_inputs=False
        )

        self.note("migrate isolated source DB and seed synthetic ORM rows + media")
        result = self.manage(src_app, ["migrate", "--noinput", "-v", "0"], timeout=900)
        self.require_manage_success(result, "native migrate in isolated source")
        seed_code = (
            "from django.contrib.auth.models import Group\n"
            "from part.models import PartCategory\n"
            f"Group.objects.create(name={self.group_marker!r})\n"
            f"PartCategory.objects.create(name={self.category_marker!r}, description='synthetic-only')\n"
        )
        result = self.manage(src_app, ["shell", "--no-imports", "-c", seed_code], timeout=180)
        self.require_manage_success(result, "ORM seed")
        self.exec_in(src_app, ["mkdir", "-m", "700", "-p", "/home/inventree/data/media"])
        self.docker(
            ["cp", str(self.media_seed), f"{src_app}:/home/inventree/data/media"],
            timeout=120,
        )
        self.runtime_secret = self.read_file(src_app, "/home/inventree/data/secret_key.txt")
        if len(self.runtime_secret.strip()) < 20:
            raise DockerTestFailure(f"[{self.stage}] synthetic app secret was not generated")
        self.redactions.append(self.runtime_secret.decode("utf-8").strip())
        for rel, expected in self.expected_media.items():
            internal = "/home/inventree/data/" + rel
            if self.read_file(src_app, internal) != expected:
                raise DockerTestFailure(f"[{self.stage}] synthetic source media seed mismatch")
        self.passed_step("isolated source migrated; synthetic ORM rows and media seeded")

        self.note("run upstream native dbbackup + mediabackup explicitly for pack")
        self.exec_in(src_app, ["mkdir", "-m", "700", "/artifacts/native-batch"])
        for subcommand, filename in (
            ("dbbackup", "source-db.dump.gz"),
            ("mediabackup", "source-media.tar.gz"),
        ):
            result = self.manage(
                src_app,
                [subcommand, "--noinput", "-v", "0", "--compress", "-O", f"/artifacts/native-batch/{filename}"],
                timeout=240,
            )
            self.require_manage_success(result, f"upstream native {subcommand}")
        if not self.path_exists(src_app, "/artifacts/native-batch/source-db.dump.gz.metadata"):
            raise DockerTestFailure(f"[{self.stage}] native metadata sidecar missing")
        self.passed_step("upstream native artifacts include database dump, .metadata sidecar, media archive")

        includes: list[str] = []
        for value in (
            "application=/opt/srb-inputs/config.yaml",
            "secret=/opt/srb-inputs/.env",
            "secret=/opt/srb-inputs/oidc.pem",
            "secret=/home/inventree/data/secret_key.txt",
            "deployment=/opt/srb-inputs/edge",
        ):
            includes += ["--include", value]
        self.note("run our pack CLI against explicit native batch")
        packed_output = self.cli(
            src_app,
            [
                "pack",
                "--database",
                "/artifacts/native-batch/source-db.dump.gz",
                "--media",
                "/artifacts/native-batch/source-media.tar.gz",
                "--output",
                "/artifacts/packages/packed.tar",
                *includes,
            ],
            timeout=300,
        )
        packed_text = self.text(packed_output.stdout) + self.text(packed_output.stderr)
        if "NOT encrypted" not in packed_text:
            raise DockerTestFailure(f"[{self.stage}] pack did not print unencrypted warning")
        self.assert_no_canary(packed_text, "pack CLI output")
        self.passed_step("pack CLI produced single private unencrypted tar from explicit native batch")

        self.note("run our backup CLI: same invocation native dbbackup + mediabackup + whitelist")
        direct_output = self.cli(
            src_app,
            ["backup", "--output", "/artifacts/packages/direct.tar", *includes],
            env=self.hostile_remote_env(),
            timeout=300,
        )
        direct_text = self.text(direct_output.stdout) + self.text(direct_output.stderr)
        if "NOT encrypted" not in direct_text:
            raise DockerTestFailure(f"[{self.stage}] backup did not print unencrypted warning")
        self.assert_no_canary(direct_text, "backup CLI output")
        self.passed_step("backup CLI completed native DB + media capture into one tar with warning")

        self.stage = "verify container file modes"
        stat_output = self.exec_in(
            src_app,
            [
                "python",
                "-c",
                "import os,stat,json; paths=['/artifacts/packages','/artifacts/packages/packed.tar','/artifacts/packages/direct.tar']; print(json.dumps({p: stat.S_IMODE(os.lstat(p).st_mode) for p in paths}))",
            ],
        )
        modes = json.loads(self.text(stat_output.stdout))
        if modes != {
            "/artifacts/packages": 0o700,
            "/artifacts/packages/packed.tar": 0o600,
            "/artifacts/packages/direct.tar": 0o600,
        }:
            raise DockerTestFailure(f"[{self.stage}] unexpected private modes: {modes}")
        if self.temp_dirs(src_app) != []:
            raise DockerTestFailure(f"[{self.stage}] private staging left behind after backup/pack")
        self.passed_step("POSIX output parent mode 0700, packages and tar members mode 0600, staging cleaned")

        host_direct = self.runroot / "direct.tar"
        host_packed = self.runroot / "packed.tar"
        self.docker(["cp", f"{src_app}:/artifacts/packages/direct.tar", str(host_direct)])
        self.docker(["cp", f"{src_app}:/artifacts/packages/packed.tar", str(host_packed)])
        self.inspect_package(host_direct, "direct")
        self.inspect_package(host_packed, "pack")
        if self.public_table_count(TARGET_DB) != 0 or self.public_table_count(GUARD_DB) < 1:
            raise DockerTestFailure(f"[{self.stage}] target DBs not in expected initial state")
        self.passed_step("package manifests/SHA-256/whitelist allowlist verified on host; no encryption confirmed")

        # Accidentally corrupt one byte of a whitelisted payload in a copy.
        self.stage = "accidental corruption guard"
        corrupted = bytearray(host_direct.read_bytes())
        offset = corrupted.find(self.canary_env.encode())
        if offset <= 0:
            raise DockerTestFailure(f"[{self.stage}] synthetic payload marker not found")
        corrupted[offset] ^= 0x01
        corrupt_host = self.runroot / "accidentally-corrupted.tar"
        corrupt_host.write_bytes(corrupted)
        self.docker(["cp", str(corrupt_host), f"{target_app}:/tmp/accidentally-corrupted.tar"])
        result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/tmp/accidentally-corrupted.tar",
                "--target-database",
                TARGET_DB,
                "--target-dir",
                "/restore/corrupt-target",
            ],
            check=False,
        )
        self.assert_cli_refused(result, "checksum mismatch", "corrupted package")
        if self.path_exists(target_app, "/restore/corrupt-target") or self.public_table_count(TARGET_DB) != 0:
            raise DockerTestFailure(f"[{self.stage}] corrupted package changed target or target DB")
        self.passed_step("accidental corruption rejected by SHA-256; target directory absent and target DB still empty")

        # A malicious (not merely corrupt) outer tar must not escape the private stage.
        self.stage = "outer archive traversal guard"
        with tarfile.open(host_direct, "r:") as archive:
            manifest_bytes = archive.extractfile("manifest.json").read()
        evil_host = self.runroot / "evil-traversal.tar"
        with tarfile.open(evil_host, "w") as archive:
            info = tarfile.TarInfo("manifest.json")
            info.size = len(manifest_bytes)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(manifest_bytes))
            info = tarfile.TarInfo("../" + self.escape_name)
            info.size = len(b"must-never-be-written")
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(b"must-never-be-written"))
        self.docker(["cp", str(evil_host), f"{target_app}:/tmp/evil-traversal.tar"])
        result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/tmp/evil-traversal.tar",
                "--target-database",
                TARGET_DB,
                "--target-dir",
                "/restore/evil-target",
            ],
            check=False,
        )
        self.assert_cli_refused(result, "traversal path", "path traversal package")
        if (
            self.path_exists(target_app, "/restore/evil-target")
            or self.path_exists(target_app, "/restore/" + self.escape_name)
            or self.path_exists(target_app, "/tmp/" + self.escape_name)
            or self.public_table_count(TARGET_DB) != 0
        ):
            raise DockerTestFailure(f"[{self.stage}] traversal member escaped or changed target")
        self.passed_step("outer tar traversal member refused; no escaped file, target absent, target DB unchanged")

        # Existing non-empty filesystem target must stay byte-for-byte intact.
        self.stage = "non-empty filesystem target guard"
        setup = (
            "import os,json,pathlib; root='/restore/occupied'; "
            "p=pathlib.Path(root); p.mkdir(mode=0o700); os.chmod(p,0o700); "
            "f=p/'keep-existing.txt'; f.write_text('synthetic-existing-data\\n'); os.chmod(f,0o600)"
        )
        self.exec_in(target_app, ["python", "-c", setup])
        result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/direct.tar",
                "--target-database",
                TARGET_DB,
                "--target-dir",
                "/restore/occupied",
            ],
            check=False,
        )
        self.assert_cli_refused(result, "not empty", "non-empty target")
        entries = json.loads(
            self.text(
                self.exec_in(
                    target_app,
                    [
                        "python",
                        "-c",
                        "from pathlib import Path; import json,os,stat; p=Path('/restore/occupied'); print(json.dumps([(x.name,stat.S_IMODE(x.lstat().st_mode)) for x in p.iterdir()]))",
                    ],
                ).stdout
            )
        )
        if entries != [["keep-existing.txt", 0o600]] or self.read_file(target_app, "/restore/occupied/keep-existing.txt") != b"synthetic-existing-data\n":
            raise DockerTestFailure(f"[{self.stage}] existing target content was changed")
        if self.public_table_count(TARGET_DB) != 0:
            raise DockerTestFailure(f"[{self.stage}] target DB changed before real restore")
        self.exec_in(target_app, ["rm", "-rf", "/restore/occupied"])
        self.passed_step("non-empty filesystem target refused; existing sentinel intact; target DB still empty")

        # The operator must explicitly name the actual configured target database.
        self.stage = "explicit target database name guard"
        result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/direct.tar",
                "--target-database",
                "deliberately-wrong-database-name",
                "--target-dir",
                "/restore/wrong-db-target",
            ],
            env=self.hostile_remote_env(),
            check=False,
        )
        self.assert_cli_refused(result, "does not match --target-database", "wrong target DB name")
        if self.path_exists(target_app, "/restore/wrong-db-target") or self.public_table_count(TARGET_DB) != 0:
            raise DockerTestFailure(f"[{self.stage}] wrong target-name refusal still changed target")
        self.passed_step("wrong --target-database refused against actual configured database; target untouched")

        # The guard must query the real configured database, not just the filesystem.
        self.stage = "non-empty real database guard"
        guard_env = self.hostile_remote_env({"INVENTREE_DB_NAME": GUARD_DB})
        result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/direct.tar",
                "--target-database",
                GUARD_DB,
                "--target-dir",
                "/restore/guard-target",
            ],
            env=guard_env,
            check=False,
        )
        self.assert_cli_refused(result, "target database is not empty", "occupied target database")
        guard_after = self.psql(GUARD_DB, "SELECT value FROM srb_guard_marker")
        if guard_after != self.guard_value or self.path_exists(target_app, "/restore/guard-target"):
            raise DockerTestFailure(f"[{self.stage}] occupied DB/target was changed despite refusal")
        self.passed_step("real occupied target DB refused by Django introspection; guard row untouched, target absent")

        # Views-only and objects outside public must not slip through introspection.
        self.stage = "view-only and other-schema database guards"
        view_result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/direct.tar",
                "--target-database",
                VIEW_DB,
                "--target-dir",
                "/restore/view-guard-target",
            ],
            env=self.hostile_remote_env({"INVENTREE_DB_NAME": VIEW_DB}),
            check=False,
        )
        view_error = self.assert_cli_refused(view_result, "relations=1", "view-only target database")
        if self.path_exists(target_app, "/restore/view-guard-target") or self.psql(
            VIEW_DB, "SELECT value FROM srb_view_only_marker"
        ) != self.guard_value:
            raise DockerTestFailure(f"[{self.stage}] view-only database was changed or not detected")
        schema_result = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/direct.tar",
                "--target-database",
                SCHEMA_DB,
                "--target-dir",
                "/restore/schema-guard-target",
            ],
            env=self.hostile_remote_env({"INVENTREE_DB_NAME": SCHEMA_DB}),
            check=False,
        )
        self.assert_cli_refused(schema_result, "other_schemas=1", "other-schema target database")
        if self.path_exists(target_app, "/restore/schema-guard-target") or self.psql(
            SCHEMA_DB, "SELECT value FROM srb_private.hidden_marker"
        ) != self.guard_value:
            raise DockerTestFailure(f"[{self.stage}] other-schema database was changed or not detected")
        if self.public_table_count(TARGET_DB) != 0:
            raise DockerTestFailure(f"[{self.stage}] real empty target changed during negative guards")
        self.passed_step("view-only and other-schema databases refused by strict catalog probe; objects/rows untouched")

        self.stage = "native restore from backup CLI package"
        restored = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/direct.tar",
                "--target-database",
                TARGET_DB,
                "--target-dir",
                "/restore/recovered",
            ],
            env=self.hostile_remote_env(),
            timeout=300,
        )
        restored_text = self.text(restored.stdout) + self.text(restored.stderr)
        if "NOT encrypted" not in restored_text:
            raise DockerTestFailure(f"[{self.stage}] restore warning absent")
        self.assert_no_canary(restored_text, "restore CLI output")
        self.check_restored(target_app, "/restore/recovered", TARGET_DB)
        self.passed_step(
            "backup package restored via native dbrestore+mediarestore: PG ORM rows, all media bytes, generated app secret and other whitelist files verified"
        )
        self.passed_step("restored staging tree: directories 0700, files 0600, no links or special files")

        self.stage = "source data protection after restore"
        for rel, expected in self.expected_media.items():
            internal = "/home/inventree/data/" + rel
            if self.read_file(src_app, internal) != expected:
                raise DockerTestFailure(f"[{self.stage}] source media was altered by restore")
        if self.read_file(src_app, "/home/inventree/data/secret_key.txt") != self.runtime_secret:
            raise DockerTestFailure(f"[{self.stage}] source secret was altered by restore")
        src_group = self.text(
            self.manage(src_app, ["shell", "--no-imports", "-c", f"from django.contrib.auth.models import Group; print(Group.objects.filter(name={self.group_marker!r}).count())"], timeout=60).stdout
        )
        if src_group != "1":
            raise DockerTestFailure(f"[{self.stage}] source database marker unexpectedly missing/changed")
        self.passed_step("source app media, generated secret and DB marker remained intact after restoring into fresh target")

        self.stage = "native restore from offline pack CLI package"
        packed_restored = self.cli(
            target_app,
            [
                "restore",
                "--package",
                "/artifacts/packages/packed.tar",
                "--target-database",
                PACKED_DB,
                "--target-dir",
                "/restore/recovered-packed",
            ],
            env=self.hostile_remote_env({"INVENTREE_DB_NAME": PACKED_DB}),
            timeout=300,
        )
        packed_restore_text = self.text(packed_restored.stdout) + self.text(packed_restored.stderr)
        if "NOT encrypted" not in packed_restore_text:
            raise DockerTestFailure(f"[{self.stage}] restore warning absent")
        self.assert_no_canary(packed_restore_text, "packed restore CLI output")
        self.check_restored(target_app, "/restore/recovered-packed", PACKED_DB)
        self.passed_step("pack CLI package also restored through native tools into another fresh DB; rows/media/config/modes verified")

        if self.temp_dirs(src_app) != [] or self.temp_dirs(target_app) != []:
            raise DockerTestFailure(f"[{self.stage}] CLI private staging directory left behind")
        self.passed_step("all private CLI staging directories removed after success and refused attempts")

    def hostile_remote_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        """Inherited remote backends must be neutralised by the CLI for native children."""
        env = {
            "INVENTREE_BACKUP_STORAGE": "storages.backends.s3boto3.S3Boto3Storage",
            "INVENTREE_BACKUP_OPTIONS": (
                '{"bucket_name":"synthetic-never-contact","location":"https://example.invalid"}'
            ),
            "INVENTREE_STORAGE_TARGET": "s3",
            "INVENTREE_S3_BUCKET_NAME": "synthetic-never-contact",
            "INVENTREE_S3_ENDPOINT_URL": "http://127.0.0.1:9",
            "INVENTREE_S3_ACCESS_KEY": "synthetic-only-not-a-key",
            "INVENTREE_S3_SECRET_KEY": "synthetic-only-not-a-secret",
            "INVENTREE_S3_LOCATION": "synthetic-never-write",
        }
        if extra:
            env.update(extra)
        return env

    # -------------------------------------------------------------- cleanup
    def cleanup(self) -> None:
        self.stage = "cleanup"
        for container in reversed(self.containers):
            subprocess.run(
                ["docker", "rm", "-f", container],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        # Only names recorded by this run are removed, never a name pattern.
        for volume in reversed(self.volumes):
            subprocess.run(
                ["docker", "volume", "rm", volume],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        for network in reversed(self.networks):
            subprocess.run(
                ["docker", "network", "rm", network],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )
        leftovers: list[str] = []
        for kind, noun in (
            ("ps", "containers"),
            ("volume", "volumes"),
            ("network", "networks"),
        ):
            if kind == "ps":
                args = ["docker", "ps", "-a", "-q", "--filter", f"label={self.label}"]
            else:
                args = ["docker", kind, "ls", "-q", "--filter", f"label={self.label}"]
            result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
            if result.stdout.strip():
                leftovers.append(noun)
        if leftovers:
            raise DockerTestFailure(
                "self-created labelled Docker resources remain: " + ", ".join(leftovers)
            )
        shutil.rmtree(self.runroot, ignore_errors=True)
        print("PASS self-created containers, network, volumes and host temp files removed", flush=True)


def main() -> int:
    test = RoundTrip()
    failure: BaseException | None = None
    try:
        test.run()
    except BaseException as exc:  # cleanup runs for asserts and interrupts
        failure = exc
    try:
        test.cleanup()
    except BaseException as cleanup_exc:
        if failure is None:
            failure = cleanup_exc
        else:
            print(f"CLEANUP ERROR: {cleanup_exc}", file=sys.stderr)
    if failure is not None:
        print(f"FAIL [{test.stage}]: {test.redact(str(failure))}", file=sys.stderr)
        return 1
    print(f"DOCKER ROUNDTRIP OK: {len(test.passed)} verified stages", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
