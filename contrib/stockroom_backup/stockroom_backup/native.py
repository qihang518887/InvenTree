"""Thin subprocess adapter over InvenTree's existing django-dbbackup commands.

Native stdout/stderr is discarded (never buffered without bound, never logged).
The empty-database probe reads only lazy Django settings and opens its own
read-only PostgreSQL transaction; it does not run ``django.setup()`` or any
AppConfig.ready() hooks.  Reports expose only the stage and exit status.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from .archive import (
    DB_MEMBER,
    DB_METADATA_MEMBER,
    MEDIA_MEMBER,
    SUPPORTED_NATIVE_CONNECTOR,
    SUPPORTED_NATIVE_ENGINE,
    BundleError,
    ensure_private_dirs,
    _chmod,
    _payload_file,
)


class NativeError(BundleError):
    pass


def find_manage_py(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    elif os.environ.get("STOCKROOM_BACKUP_MANAGE_PY"):
        candidates.append(Path(os.environ["STOCKROOM_BACKUP_MANAGE_PY"]))
    elif os.environ.get("INVENTREE_BACKEND_DIR"):
        candidates.append(
            Path(os.environ["INVENTREE_BACKEND_DIR"]) / "InvenTree" / "manage.py"
        )
    else:
        candidates.append(
            Path(__file__).resolve().parents[3]
            / "src"
            / "backend"
            / "InvenTree"
            / "manage.py"
        )
    candidate = candidates[0]
    try:
        st = candidate.lstat()
    except OSError:
        raise NativeError(
            "cannot locate InvenTree manage.py; pass --manage-py or set "
            "STOCKROOM_BACKUP_MANAGE_PY"
        ) from None
    if not stat.S_ISREG(st.st_mode):
        raise NativeError("InvenTree manage.py must be a regular file")
    return candidate.resolve()


def _runtime_env(work: Path, overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    tmp = work / "tmp"
    ensure_private_dirs(tmp)
    local_backup = work / "runtime-backup"
    ensure_private_dirs(local_backup)
    for key in ("TMPDIR", "TEMP", "TMP"):
        env[key] = str(tmp)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["DJANGO_SETTINGS_MODULE"] = "InvenTree.settings"
    # Never inherit a remote dbbackup backend (S3/SFTP/etc.) or its options.
    # -O/-I already use local paths; overriding the settings too prevents
    # backend construction, credential logging or accidental remote writes.
    env["INVENTREE_BACKUP_STORAGE"] = "django.core.files.storage.FileSystemStorage"
    env["INVENTREE_BACKUP_OPTIONS"] = json.dumps(
        {"location": str(local_backup)}, separators=(",", ":")
    )
    # STORAGES["default"] (used by native mediabackup/mediarestore) is selected
    # by InvenTree's storage target.  Force the local filesystem instead of
    # inheriting S3/SFTP settings from the parent or a config file.
    env["INVENTREE_STORAGE_TARGET"] = "local"
    if overrides:
        env.update(overrides)
    return env


def _run_manage(
    manage_py: Path,
    args: list[str],
    work: Path,
    overrides: dict[str, str] | None = None,
) -> None:
    env = _runtime_env(work, overrides)
    command = [sys.executable, str(manage_py), *args]
    try:
        result = subprocess.run(
            command,
            cwd=str(manage_py.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        raise NativeError(f"could not start native '{args[0]}' command") from None
    if result.returncode != 0:
        raise NativeError(
            f"native '{args[0]}' failed with exit status {result.returncode}; "
            "native output suppressed to avoid disclosing data"
        )


def _require_native_regular(path: Path, label: str) -> None:
    try:
        st = path.lstat()
    except OSError:
        raise NativeError(f"native command did not create {label}") from None
    if not stat.S_ISREG(st.st_mode):
        raise NativeError(f"native {label} is not a regular file")
    try:
        _chmod(path, 0o600)
    except OSError:
        raise NativeError(f"cannot protect native {label}") from None


def native_backup(manage_py: Path, payload: Path, work: Path) -> None:
    """Run native dbbackup then mediabackup once, into this private staging dir."""
    _assert_local_backup_storage(manage_py, work)
    db_path = _payload_file(payload, DB_MEMBER)
    metadata_path = _payload_file(payload, DB_METADATA_MEMBER)
    media_path = _payload_file(payload, MEDIA_MEMBER)
    ensure_private_dirs(db_path.parent)
    ensure_private_dirs(media_path.parent)
    _run_manage(
        manage_py,
        ["dbbackup", "--noinput", "-v", "0", "--compress", "-O", str(db_path)],
        work,
    )
    _require_native_regular(db_path, "database dump")
    _require_native_regular(metadata_path, "database metadata sidecar")
    _run_manage(
        manage_py,
        ["mediabackup", "--noinput", "-v", "0", "--compress", "-O", str(media_path)],
        work,
    )
    _require_native_regular(media_path, "media archive")


def _private_runtime_overrides(work: Path) -> dict[str, str]:
    """Keep Django startup paths used only for database work inside private staging."""
    return {
        "INVENTREE_MEDIA_ROOT": str(work / "runtime-media"),
        "INVENTREE_STATIC_ROOT": str(work / "runtime-static"),
    }


_EMPTY_PROBE_SOURCE = r"""
import json
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "InvenTree.settings")

# Lazy settings only: deliberately no django.setup(), no app registry, no
# management command, so no ready() hook can write to the inspected database.
from django.conf import settings
from django.core.files.storage import storages

database = settings.DATABASES.get("default", {})
if database.get("ENGINE") != "django.db.backends.postgresql":
    print("__SRB_PREFLIGHT__=" + json.dumps({"supported": False}))
    raise SystemExit(0)

import psycopg

options = dict(database.get("OPTIONS") or {})
options.pop("isolation_level", None)
options["application_name"] = "stockroom-backup-empty-probe"
options.setdefault("connect_timeout", 10)
connection = psycopg.connect(
    dbname=database.get("NAME") or None,
    user=database.get("USER") or None,
    password=database.get("PASSWORD") or None,
    host=database.get("HOST") or None,
    port=database.get("PORT") or None,
    **options,
)
query = '''
WITH user_ns AS (
    SELECT oid, nspname FROM pg_namespace
    WHERE nspname !~ '^pg_'
      AND nspname NOT IN ('information_schema', 'public')
),
relations AS (
    SELECT count(*) AS n FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
      AND c.relkind IN ('r','p','v','m','S','f','i','I')
),
routines AS (
    SELECT count(*) AS n FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
),
types AS (
    SELECT count(*) AS n FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
),
extensions AS (
    SELECT count(*) AS n FROM pg_extension WHERE extname <> 'plpgsql'
),
large_objects AS (
    SELECT count(*) AS n FROM pg_largeobject_metadata
),
schemas AS (
    SELECT count(*) AS n FROM user_ns
)
SELECT relations.n, routines.n, types.n, extensions.n, large_objects.n, schemas.n
FROM relations, routines, types, extensions, large_objects, schemas
'''
try:
    # Enforce at the database itself that this session cannot modify anything.
    with connection.transaction():
        connection.execute("SET TRANSACTION READ ONLY")
        counts = connection.execute(query).fetchone()
finally:
    connection.close()
try:
    actual_default = storages["default"]
    default_backend = (
        type(actual_default).__module__ + "." + type(actual_default).__name__
    )
    default_location = str(getattr(actual_default, "location", ""))
except Exception:
    print("__SRB_PREFLIGHT__=" + json.dumps({"supported": False, "storage_ok": False}))
    raise SystemExit(0)
result = {
    "supported": True,
    "engine": database.get("ENGINE"),
    "database_name": database.get("NAME"),
    "backup_storage": (settings.STORAGES.get("dbbackup") or {}).get("BACKEND"),
    "backup_location": str(
        ((settings.STORAGES.get("dbbackup") or {}).get("OPTIONS") or {}).get("location", "")
    ),
    "default_storage": (settings.STORAGES.get("default") or {}).get("BACKEND"),
    "default_backend": default_backend,
    "default_location": default_location,
    "relations": counts[0],
    "routines": counts[1],
    "types": counts[2],
    "extensions": counts[3],
    "large_objects": counts[4],
    "other_schemas": counts[5],
}
print("__SRB_PREFLIGHT__=" + json.dumps(result))
""".strip()


_LOCAL_STORAGE_PROBE_SOURCE = r"""
import json
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "InvenTree.settings")
from django.conf import settings
from django.core.files.storage import storages

storage = settings.STORAGES.get("dbbackup") or {}
actual_default = storages["default"]
print("__SRB_STORAGE__=" + json.dumps({
    "backup_storage": storage.get("BACKEND"),
    "backup_location": str((storage.get("OPTIONS") or {}).get("location", "")),
    "default_storage": (settings.STORAGES.get("default") or {}).get("BACKEND"),
    "default_backend": type(actual_default).__module__ + "." + type(actual_default).__name__,
    "default_location": str(getattr(actual_default, "location", "")),
}))
""".strip()


def _probe_env(
    work: Path, *, keep_media_root: bool = False, media_root: str | None = None
) -> dict[str, str]:
    env = _runtime_env(work)
    if keep_media_root:
        # Backup reads the real (local) media root. Restore overrides it with
        # the new private recovery directory before checking the actual object.
        env["INVENTREE_STATIC_ROOT"] = str(work / "runtime-static")
        if media_root is not None:
            env["INVENTREE_MEDIA_ROOT"] = media_root
    else:
        env.update(_private_runtime_overrides(work))
    # Lazy settings import may otherwise generate runtime files in a production
    # data directory.  These paths are not used for database selection.
    env.update(
        {
            "INVENTREE_SECRET_KEY_FILE": str(work / "runtime-secret-key.txt"),
            "INVENTREE_OIDC_PRIVATE_KEY_FILE": str(work / "runtime-oidc.pem"),
            "INVENTREE_PLUGIN_FILE": str(work / "runtime-plugins.txt"),
            "INVENTREE_PLUGIN_DIR": str(work / "runtime-plugins"),
            "INVENTREE_BACKUP_DIR": str(work / "runtime-backup"),
        }
    )
    return env


def _run_lazy_settings_probe(
    code: str,
    marker: bytes,
    manage_py: Path,
    work: Path,
    *,
    keep_media_root: bool = False,
    media_root: str | None = None,
) -> dict:
    """Read a tiny JSON report from a process which never loads the app registry."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(manage_py.parent),
            env=_probe_env(
                work, keep_media_root=keep_media_root, media_root=media_root
            ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise NativeError("preflight process could not start or timed out") from None
    if result.returncode != 0:
        raise NativeError("preflight was inconclusive; refusing to restore or back up")
    lines = [line[len(marker):] for line in result.stdout.splitlines() if line.startswith(marker)]
    if len(lines) != 1 or len(result.stdout) > 64 * 1024:
        raise NativeError("preflight returned an inconclusive result; refusing to continue")
    try:
        report = json.loads(lines[0].decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise NativeError("preflight returned invalid output; refusing to continue") from None
    if not isinstance(report, dict):
        raise NativeError("preflight returned invalid output; refusing to continue")
    return report


def _check_local_storage(report: dict, work: Path) -> None:
    expected_location = (work / "runtime-backup").resolve()
    try:
        actual_location = Path(str(report.get("backup_location", ""))).resolve()
    except (OSError, RuntimeError):
        actual_location = None
    if (
        report.get("backup_storage") != "django.core.files.storage.FileSystemStorage"
        or actual_location != expected_location
        or report.get("default_storage")
        != "django.core.files.storage.FileSystemStorage"
        or not str(report.get("default_backend", "")).endswith(".FileSystemStorage")
    ):
        observed = ", ".join(
            f"{key}={report.get(key)!r}"
            for key in (
                "backup_storage",
                "backup_location",
                "default_storage",
                "default_backend",
                "default_location",
            )
        )
        raise NativeError(
            "native backup/restore storage could not be forced to the private local "
            f"filesystem; refusing to continue ({observed})"
        )


def _assert_local_backup_storage(manage_py: Path, work: Path) -> None:
    report = _run_lazy_settings_probe(
        _LOCAL_STORAGE_PROBE_SOURCE,
        b"__SRB_STORAGE__=",
        manage_py,
        work,
        keep_media_root=True,
    )
    _check_local_storage(report, work)
    if not report.get("default_location"):
        raise NativeError("could not verify the local media root for native backup")


def _assert_restore_media_storage(manage_py: Path, work: Path, media_root: Path) -> None:
    """Verify the actual default storage class/location used by mediarestore."""
    report = _run_lazy_settings_probe(
        _LOCAL_STORAGE_PROBE_SOURCE,
        b"__SRB_STORAGE__=",
        manage_py,
        work,
        keep_media_root=True,
        media_root=str(media_root),
    )
    _check_local_storage(report, work)
    try:
        actual_location = Path(str(report.get("default_location", ""))).resolve()
    except (OSError, RuntimeError):
        actual_location = None
    if actual_location != media_root.resolve():
        raise NativeError(
            "actual default media storage location does not match the new private "
            "recovery target; refusing native mediarestore"
        )


def database_is_empty(manage_py: Path, work: Path, expected_database: str) -> None:
    """Fail closed unless a real read-only catalog query finds zero objects.

    Checks every non-system schema and relations (tables, partitioned tables,
    views, materialized views, sequences, foreign tables, indexes), routines,
    types, non-default extensions, large objects, and extra schemas.  This is
    deliberately stricter than Django introspection's default table list.
    Other database engines are refused rather than probed weakly.
    """
    report = _run_lazy_settings_probe(
        _EMPTY_PROBE_SOURCE, b"__SRB_PREFLIGHT__=", manage_py, work
    )
    if report.get("supported") is not True:
        raise NativeError(
            "empty-target preflight supports only PostgreSQL; refusing unsupported database engine"
        )
    _check_local_storage(report, work)
    if report.get("engine") != SUPPORTED_NATIVE_ENGINE:
        raise NativeError(
            "configured database engine is not the supported PostgreSQL engine; refusing restore"
        )
    actual_name = report.get("database_name")
    if not isinstance(actual_name, str) or actual_name != expected_database:
        raise NativeError(
            "configured database does not match --target-database; refusing to restore"
        )
    counters = ("relations", "routines", "types", "extensions", "large_objects", "other_schemas")
    if any(
        isinstance(report.get(key), bool)
        or not isinstance(report.get(key), int)
        or report[key] < 0
        for key in counters
    ):
        raise NativeError("target database preflight returned invalid output")
    occupied = {key: report[key] for key in counters if report[key] > 0}
    if occupied:
        summary = ", ".join(f"{key}={value}" for key, value in occupied.items())
        raise NativeError(
            f"target database is not empty ({summary}); refusing to restore"
        )


def native_restore_database(manage_py: Path, payload: Path, work: Path) -> None:
    db_path = _payload_file(payload, DB_MEMBER)
    overrides = _private_runtime_overrides(work)
    # django-dbbackup's binary PostgreSQL connector can emit --if-exists without
    # --clean when only --no-drop is passed (pg_restore then rejects the command).
    # Disable both flags in connector options as well as passing --no-drop.
    overrides["INVENTREE_BACKUP_CONNECTOR_OPTIONS"] = json.dumps(
        {"DROP": False, "IF_EXISTS": False}, separators=(",", ":")
    )
    overrides["INVENTREE_BACKUP_RESTORE_ALLOW_NEWER_VERSION"] = "False"
    _run_manage(
        manage_py,
        [
            "dbrestore",
            "--noinput",
            "-v",
            "0",
            "--uncompress",
            "--no-drop",
            "--database",
            "default",
            "-I",
            str(db_path),
        ],
        work,
        overrides,
    )


def native_restore_media(
    manage_py: Path, payload: Path, work: Path, target: Path
) -> None:
    media_root = target / "media"
    ensure_private_dirs(media_root)
    _assert_restore_media_storage(manage_py, work, media_root)
    overrides = _private_runtime_overrides(work)
    overrides["INVENTREE_MEDIA_ROOT"] = str(media_root)
    media_path = _payload_file(payload, MEDIA_MEMBER)
    _run_manage(
        manage_py,
        ["mediarestore", "--noinput", "-v", "0", "--uncompress", "-I", str(media_path)],
        work,
        overrides,
    )
