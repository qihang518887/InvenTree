"""Private filesystem helpers and the single-file, unencrypted tar format.

The SHA-256 manifest detects accidental corruption.  It is not a signature:
anyone who can rewrite the package can also rewrite its manifest.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import time
import gzip
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import FORMAT

CHUNK_SIZE = 1024 * 1024
MANIFEST = "manifest.json"
MAX_MANIFEST_SIZE = 4 * 1024 * 1024
MAX_CONFIG_FILES = 10000
CATEGORIES = ("application", "secret", "deployment")
DB_MEMBER = "native/database/database.dump.gz"
DB_METADATA_MEMBER = DB_MEMBER + ".metadata"
MEDIA_MEMBER = "native/media/media.tar.gz"
NATIVE_MEMBERS = (DB_MEMBER, DB_METADATA_MEMBER, MEDIA_MEMBER)
SUPPORTED_NATIVE_ENGINE = "django.db.backends.postgresql"
SUPPORTED_NATIVE_CONNECTOR = "dbbackup.db.postgresql.PgDumpBinaryConnector"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_POSIX = os.name == "posix"

# These names are either commonly served directly or are build output roots.
# The configured InvenTree media/static roots are checked separately below.
_WEB_NAMES = frozenset(
    {
        "media",
        "static",
        "staticfiles",
        "public",
        "www",
        "wwwroot",
        "webroot",
        "htdocs",
        "html",
        "frontend",
        "dist",
        "build",
    }
)
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


class BundleError(Exception):
    """An expected, user-reportable error.

    Messages must never include configuration values, database contents, or
    captured output from native commands.
    """


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


def _chmod(path: Path, mode: int) -> None:
    if _POSIX:
        os.chmod(path, mode)


def make_private_dir(path: Path) -> None:
    """Create one new directory with mode 0700 (no parents)."""
    path = Path(path)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        raise BundleError("a private directory destination already exists") from None
    except OSError:
        raise BundleError("cannot create a private directory") from None
    try:
        _chmod(path, 0o700)
    except OSError:
        raise BundleError("cannot set private directory permissions") from None


def ensure_private_dirs(path: Path) -> None:
    """Create missing directories as 0700; existing directories are untouched."""
    missing: list[Path] = []
    cursor = Path(path)
    while True:
        try:
            st = cursor.lstat()
        except FileNotFoundError:
            missing.append(cursor)
            parent = cursor.parent
            if parent == cursor:
                raise BundleError("cannot locate a directory ancestor") from None
            cursor = parent
            continue
        if not stat.S_ISDIR(st.st_mode):
            raise BundleError("a parent of a private directory is not a directory")
        break
    for directory in reversed(missing):
        make_private_dir(directory)


def _require_private_dir(path: Path) -> None:
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise BundleError("private directory does not exist") from None
    if not stat.S_ISDIR(st.st_mode):
        raise BundleError("destination must be a real directory, not a link or file")
    if _POSIX and (
        stat.S_IMODE(st.st_mode) != 0o700 or st.st_uid != os.geteuid()
    ):
        raise BundleError(
            "directory must be private: mode 0700 and owned by the current user"
        )


def ensure_not_web_accessible(path: Path, env: dict[str, str] | None = None) -> None:
    """Refuse writes below known web directories or configured InvenTree roots."""
    env = os.environ if env is None else env
    resolved = Path(os.path.abspath(os.fspath(path))).resolve(strict=False)
    for part in resolved.parts:
        if part.casefold() in _WEB_NAMES:
            raise BundleError(
                "refusing to write into a Web-accessible directory name; "
                "choose a dedicated private directory outside media/static/www trees"
            )
    for name in ("INVENTREE_MEDIA_ROOT", "INVENTREE_STATIC_ROOT"):
        configured = env.get(name)
        if not configured:
            continue
        try:
            root = Path(configured).resolve(strict=False)
        except (OSError, RuntimeError):
            raise BundleError(f"cannot resolve configured {name}") from None
        if resolved == root or root in resolved.parents:
            raise BundleError(
                "refusing to write inside the configured InvenTree media/static root"
            )


def prepare_output_destination(output: str | os.PathLike[str]) -> Path:
    """Validate a new package path and prepare a private 0700 parent.

    Existing packages are never overwritten.  Existing parents are never
    chmod-ed: they must already be 0700 and owned by the caller on POSIX.
    """
    dest = Path(os.path.abspath(os.path.expanduser(os.fspath(output))))
    ensure_not_web_accessible(dest)
    if _lexists(dest):
        raise BundleError("output already exists; refusing to overwrite a backup")
    parent = dest.parent
    if _lexists(parent):
        _require_private_dir(parent)
    else:
        ensure_private_dirs(parent)
        _require_private_dir(parent)
    return dest


def validate_archive_name(name: str) -> str:
    """Accept only portable relative names; reject traversal and special syntax."""
    if not isinstance(name, str) or not name or len(name) > 4096:
        raise BundleError("package contains an invalid path")
    if name.startswith("/") or "\\" in name or ":" in name:
        raise BundleError("package contains an absolute or non-portable path")
    if any(ord(ch) < 32 or ch in '<>"|?*' for ch in name):
        raise BundleError("package contains control characters or unsafe path syntax")
    parts = name.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.endswith((" ", ".")):
            raise BundleError("package contains an empty, dot, or traversal path")
        if part.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
            raise BundleError("package contains a reserved device filename")
    if PurePosixPath(*parts).as_posix() != name or len(parts) > 128:
        raise BundleError("package contains a non-canonical path")
    return name


def _payload_file(payload: Path, name: str) -> Path:
    validate_archive_name(name)
    dest = payload.joinpath(*name.split("/"))
    try:
        dest.relative_to(payload)
    except ValueError:
        raise BundleError("package path escapes its staging directory") from None
    return dest


def _check_regular_file(path: Path, label: str) -> os.stat_result:
    try:
        st = path.lstat()
    except OSError:
        raise BundleError(f"{label} is missing or unreadable") from None
    if not stat.S_ISREG(st.st_mode):
        raise BundleError(f"{label} must be a regular file (symbolic links are refused)")
    return st


def sha256_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def snapshot_file(source: Path, dest: Path, label: str) -> tuple[int, str]:
    """Copy one regular source into private staging, hashing the exact bytes."""
    source = Path(source)
    source_stat = _check_regular_file(source, label)
    ensure_private_dirs(dest.parent)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        src_fd = os.open(source, flags)
    except OSError:
        raise BundleError(f"cannot open {label} as a regular file") from None
    try:
        opened = os.fstat(src_fd)
        if not stat.S_ISREG(opened.st_mode) or (
            opened.st_dev, opened.st_ino
        ) != (source_stat.st_dev, source_stat.st_ino):
            raise BundleError(f"{label} changed while it was being opened")
        try:
            dst_fd = os.open(
                dest,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_BINARY", 0),
                0o600,
            )
        except OSError:
            raise BundleError("cannot create a private staging file") from None
        try:
            if _POSIX:
                os.fchmod(dst_fd, 0o600)
            digest = hashlib.sha256()
            copied = 0
            with os.fdopen(src_fd, "rb", closefd=True) as src, os.fdopen(
                dst_fd, "wb", closefd=True
            ) as dst:
                src_fd = -1
                dst_fd = -1
                while chunk := src.read(CHUNK_SIZE):
                    dst.write(chunk)
                    digest.update(chunk)
                    copied += len(chunk)
            if copied != opened.st_size:
                raise BundleError(f"{label} changed while it was being read")
            return copied, digest.hexdigest()
        finally:
            if src_fd != -1:
                os.close(src_fd)
            if dst_fd != -1:
                os.close(dst_fd)
    finally:
        if src_fd != -1:
            os.close(src_fd)


def normalize_manifest(manifest: object) -> dict:
    """Validate the closed v1 schema and return a JSON-ready copy."""
    if not isinstance(manifest, dict) or set(manifest) != {
        "format",
        "encryption",
        "created_at",
        "native",
        "configuration",
    }:
        raise BundleError("manifest has an unsupported structure or version")
    if manifest["format"] != FORMAT or manifest["encryption"] != "none":
        raise BundleError("package is not an unencrypted stockroom-backup/1 package")
    created = manifest["created_at"]
    if not isinstance(created, str) or not created or len(created) > 64:
        raise BundleError("manifest timestamp is invalid")

    def entry(value: object, member: str) -> dict:
        if not isinstance(value, dict) or set(value) != {"member", "sha256", "size"}:
            raise BundleError("manifest entry has an unsupported structure")
        if value["member"] != member:
            raise BundleError("manifest native member has an unexpected name")
        if not isinstance(value["sha256"], str) or not _SHA256.fullmatch(
            value["sha256"]
        ):
            raise BundleError("manifest checksum is invalid")
        size = value["size"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise BundleError("manifest size is invalid")
        return {"member": member, "sha256": value["sha256"], "size": size}

    native = manifest["native"]
    if not isinstance(native, dict) or set(native) != {
        "database",
        "database_metadata",
        "media",
    }:
        raise BundleError("manifest native section is invalid")
    normalized_native = {
        "database": entry(native["database"], DB_MEMBER),
        "database_metadata": entry(native["database_metadata"], DB_METADATA_MEMBER),
        "media": entry(native["media"], MEDIA_MEMBER),
    }

    configs = manifest["configuration"]
    if not isinstance(configs, list) or len(configs) > MAX_CONFIG_FILES:
        raise BundleError("manifest configuration list is invalid")
    normalized_configs = []
    seen: set[str] = set()
    for item in configs:
        if not isinstance(item, dict) or set(item) != {
            "category",
            "path",
            "sha256",
            "size",
        }:
            raise BundleError("manifest configuration entry is invalid")
        category = item["category"]
        rel = item["path"]
        if category not in CATEGORIES or not isinstance(rel, str):
            raise BundleError("manifest configuration category is invalid")
        validate_archive_name(rel)
        member = f"configuration/{category}/{rel}"
        validate_archive_name(member)
        if member in seen:
            raise BundleError("manifest lists a configuration member twice")
        seen.add(member)
        checked = entry(
            {"member": member, "sha256": item["sha256"], "size": item["size"]},
            member,
        )
        normalized_configs.append(
            {
                "category": category,
                "path": rel,
                "sha256": checked["sha256"],
                "size": checked["size"],
            }
        )
    normalized_configs.sort(key=lambda item: (item["category"], item["path"]))
    return {
        "format": FORMAT,
        "encryption": "none",
        "created_at": created,
        "native": normalized_native,
        "configuration": normalized_configs,
    }


def expected_members(manifest: dict) -> dict[str, dict]:
    expected = {
        item["member"]: item for item in manifest["native"].values()
    }
    for item in manifest["configuration"]:
        member = f"configuration/{item['category']}/{item['path']}"
        expected[member] = {
            "member": member,
            "sha256": item["sha256"],
            "size": item["size"],
        }
    return expected


def validate_native_metadata(path: Path) -> None:
    """Allow only the verified PostgreSQL custom-dump native connector.

    dbrestore trusts the connector class named in the metadata sidecar.  A
    different connector could change restore flags or where it connects, so
    anything other than the native custom-dump connector is refused rather
    than passed through to native restore.
    """
    _check_regular_file(path, "native database metadata")
    try:
        if path.stat().st_size > MAX_MANIFEST_SIZE:
            raise BundleError("native database metadata is unexpectedly large")
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except BundleError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise BundleError("native database metadata is not valid JSON") from None
    if not isinstance(metadata, dict):
        raise BundleError("native database metadata is not a JSON object")
    if metadata.get("engine") != SUPPORTED_NATIVE_ENGINE:
        raise BundleError("native database metadata engine is not supported PostgreSQL")
    if metadata.get("connector") != SUPPORTED_NATIVE_CONNECTOR:
        raise BundleError(
            "native database metadata connector is not the supported "
            "PostgreSQL PgDumpBinaryConnector"
        )


def validate_native_database(path: Path) -> None:
    """Require gzip(PostgreSQL custom-format dump), not arbitrary bytes.

    ``pg_dump --format=custom`` starts with PGDMP inside the gzip stream.
    Together with the metadata allowlist this pins native restore to
    PgDumpBinaryConnector / pg_restore, where --no-drop is effective.
    """
    _check_regular_file(path, "native database backup")
    try:
        with gzip.open(path, "rb") as handle:
            magic = handle.read(5)
    except (OSError, EOFError):
        raise BundleError("cannot read native database backup") from None
    if magic != b"PGDMP":
        raise BundleError(
            "native database backup is not a gzip-compressed PostgreSQL custom-format "
            "dump (PGDMP); use the native dbbackup --compress output"
        )


def validate_native_media(path: Path) -> None:
    """Inspect native media tar headers before handing them to mediarestore.

    Native mediarestore iterates archive entries.  The outer bundle path checks
    alone are not sufficient if a selected native archive itself has unsafe
    member names or link/device entries.
    """
    _check_regular_file(path, "native media archive")
    seen: set[str] = set()
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            for member in archive:
                if not member.isreg() or member.sparse is not None:
                    raise BundleError(
                        "native media archive contains a non-regular or sparse entry"
                    )
                name = validate_archive_name(member.name)
                if name in seen:
                    raise BundleError("native media archive contains a duplicate entry")
                seen.add(name)
    except BundleError:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError):
        raise BundleError("native media archive is not a readable gzip tar") from None


def validate_staged_payload(payload: Path) -> None:
    validate_native_database(payload.joinpath(*DB_MEMBER.split("/")))
    validate_native_metadata(payload.joinpath(*DB_METADATA_MEMBER.split("/")))
    validate_native_media(payload.joinpath(*MEDIA_MEMBER.split("/")))


def parse_include(value: str) -> tuple[str, str]:
    category, separator, source = value.partition("=")
    if not separator or category not in CATEGORIES or not source:
        raise BundleError(
            "--include must be CATEGORY=SOURCE with CATEGORY one of "
            + ", ".join(CATEGORIES)
        )
    return category, source


def snapshot_configuration(
    includes: list[str], payload: Path, work: Path
) -> list[dict]:
    """Snapshot explicitly whitelisted files; never follow symbolic links."""
    entries: list[dict] = []
    seen: set[str] = set()
    work_resolved = work.resolve()
    for raw in includes:
        category, raw_source = parse_include(raw)
        source = Path(os.path.abspath(os.path.expanduser(raw_source)))
        st = _check_regular_file_or_dir(source)
        if not source.name:
            raise BundleError("filesystem root cannot be whitelisted as a source")
        if stat.S_ISDIR(st.st_mode):
            resolved = source.resolve()
            if work_resolved == resolved or resolved in work_resolved.parents:
                raise BundleError(
                    "configuration directory must not contain the private staging area"
                )
            found = 0
            for file_path, rel_parts in _walk_regular_tree(source, (source.name,)):
                found += 1
                _snapshot_config_file(
                    file_path, category, rel_parts, payload, entries, seen
                )
            if found == 0:
                raise BundleError("whitelisted configuration directory has no files")
        else:
            _snapshot_config_file(
                source, category, (source.name,), payload, entries, seen
            )
    entries.sort(key=lambda item: (item["category"], item["path"]))
    return entries


def _check_regular_file_or_dir(path: Path) -> os.stat_result:
    try:
        st = path.lstat()
    except OSError:
        raise BundleError("whitelisted configuration source is missing") from None
    if stat.S_ISLNK(st.st_mode):
        raise BundleError("symbolic links are not allowed in whitelisted sources")
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        raise BundleError("whitelisted sources must be regular files or directories")
    return st


def _walk_regular_tree(directory: Path, prefix: tuple[str, ...]):
    try:
        with os.scandir(directory) as iterator:
            children = sorted(iterator, key=lambda item: item.name)
    except OSError:
        raise BundleError("cannot list a whitelisted configuration directory") from None
    for child in children:
        path = Path(child.path)
        try:
            st = path.lstat()
        except OSError:
            raise BundleError("cannot inspect a whitelisted configuration file") from None
        rel_parts = prefix + (child.name,)
        # Validate before descending; this rejects odd names and reserved devices.
        validate_archive_name("configuration/" + "/".join(rel_parts))
        if stat.S_ISREG(st.st_mode):
            yield path, rel_parts
        elif stat.S_ISDIR(st.st_mode):
            yield from _walk_regular_tree(path, rel_parts)
        elif stat.S_ISLNK(st.st_mode):
            raise BundleError("symbolic links are not allowed in whitelisted directories")
        else:
            raise BundleError("special files are not allowed in whitelisted directories")


def _snapshot_config_file(
    source: Path,
    category: str,
    rel_parts: tuple[str, ...],
    payload: Path,
    entries: list[dict],
    seen: set[str],
) -> None:
    rel = "/".join(rel_parts)
    member = validate_archive_name(f"configuration/{category}/{rel}")
    if member in seen:
        raise BundleError("two whitelisted sources map to the same package path")
    seen.add(member)
    dest = _payload_file(payload, member)
    size, digest = snapshot_file(source, dest, "whitelisted configuration file")
    entries.append(
        {"category": category, "path": rel, "sha256": digest, "size": size}
    )


def snapshot_pack_input(database: Path, media: Path, payload: Path):
    """Snapshot explicit native outputs; the sidecar must be DATABASE + '.metadata'."""
    database = Path(database)
    metadata = Path(str(database) + ".metadata")
    pairs = [
        (database, DB_MEMBER, "native database backup"),
        (Path(metadata), DB_METADATA_MEMBER, "native database metadata"),
        (Path(media), MEDIA_MEMBER, "native media archive"),
    ]
    for source, member, label in pairs:
        snapshot_file(source, _payload_file(payload, member), label)


def build_manifest(payload: Path, configuration: list[dict]) -> dict:
    created = (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    native = {}
    for key, member in (
        ("database", DB_MEMBER),
        ("database_metadata", DB_METADATA_MEMBER),
        ("media", MEDIA_MEMBER),
    ):
        path = _payload_file(payload, member)
        size, digest = sha256_file(path)
        native[key] = {"member": member, "sha256": digest, "size": size}
    manifest = {
        "format": FORMAT,
        "encryption": "none",
        "created_at": created,
        "native": native,
        "configuration": configuration,
    }
    return normalize_manifest(manifest)


def write_package(payload: Path, manifest: dict, dest: Path) -> None:
    """Stream a private tar directly to a new 0600 output; clean partial output."""
    manifest = normalize_manifest(manifest)
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(manifest_bytes) > MAX_MANIFEST_SIZE:
        raise BundleError("manifest is unexpectedly large")
    expected = expected_members(manifest)
    order = [MANIFEST, *NATIVE_MEMBERS]
    order += sorted(
        member for member in expected if member not in NATIVE_MEMBERS
    )
    now = int(time.time())
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(dest, flags, 0o600)
    except FileExistsError:
        raise BundleError("output already exists; refusing to overwrite a backup") from None
    except OSError:
        raise BundleError("cannot create the package output file") from None
    handle = None
    complete = False
    try:
        if _POSIX:
            os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "wb")
        fd = -1
        with tarfile.open(
            fileobj=handle, mode="w|", format=tarfile.PAX_FORMAT
        ) as archive:
            def add_bytes(name: str, data: bytes) -> None:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o600
                info.mtime = now
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                archive.addfile(info, io.BytesIO(data))

            add_bytes(MANIFEST, manifest_bytes)
            for member in order:
                if member == MANIFEST:
                    continue
                path = _payload_file(payload, member)
                st = _check_regular_file(path, "private staging file")
                if st.st_size != expected[member]["size"]:
                    raise BundleError("private staging changed before packaging")
                info = tarfile.TarInfo(member)
                info.size = st.st_size
                info.mode = 0o600
                info.mtime = now
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with path.open("rb") as source:
                    archive.addfile(info, source)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        complete = True
    except BundleError:
        raise
    except (OSError, tarfile.TarError, ValueError):
        raise BundleError("failed while streaming the package; partial output removed") from None
    finally:
        if handle is not None:
            handle.close()
        if fd != -1:
            os.close(fd)
        if not complete:
            try:
                os.unlink(dest)
            except OSError:
                pass


def _reject_duplicate_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BundleError("manifest contains duplicate keys")
        result[key] = value
    return result


def read_package(package: Path, payload: Path) -> dict:
    """Verify manifest + SHA-256 and stage payload privately, without seeking back.

    Nothing outside the private work directory is written here.  The caller
    performs native preflight checks before touching the recovery target.
    """
    _check_regular_file(package, "backup package")
    try:
        raw = package.open("rb")
    except OSError:
        raise BundleError("cannot open the backup package") from None
    manifest = None
    seen: set[str] = set()
    expected: dict[str, dict] = {}
    try:
        with raw, tarfile.open(fileobj=raw, mode="r|") as archive:
            first = archive.next()
            if (
                first is None
                or first.name != MANIFEST
                or not first.isreg()
                or first.sparse is not None
                or first.size > MAX_MANIFEST_SIZE
            ):
                raise BundleError("package must start with one regular manifest")
            stream = archive.extractfile(first)
            if stream is None:
                raise BundleError("cannot read the package manifest")
            raw_manifest = stream.read(MAX_MANIFEST_SIZE + 1)
            if len(raw_manifest) != first.size:
                raise BundleError("package manifest is truncated")
            try:
                parsed = json.loads(
                    raw_manifest.decode("utf-8"),
                    object_pairs_hook=_reject_duplicate_json_keys,
                )
            except BundleError:
                raise
            except (UnicodeError, json.JSONDecodeError):
                raise BundleError("package manifest is not valid UTF-8 JSON") from None
            manifest = normalize_manifest(parsed)
            expected = expected_members(manifest)

            while True:
                member = archive.next()
                if member is None:
                    break
                if not member.isreg() or member.sparse is not None:
                    raise BundleError(
                        "package contains a non-regular, linked, or sparse entry"
                    )
                name = validate_archive_name(member.name)
                if name not in expected or name in seen:
                    raise BundleError("package contains an unlisted or duplicate entry")
                entry = expected[name]
                if member.size != entry["size"]:
                    raise BundleError("package member size does not match manifest")
                dest = _payload_file(payload, name)
                ensure_private_dirs(dest.parent)
                try:
                    fd = os.open(
                        dest,
                        os.O_WRONLY
                        | os.O_CREAT
                        | os.O_EXCL
                        | getattr(os, "O_BINARY", 0),
                        0o600,
                    )
                except OSError:
                    raise BundleError("cannot stage a verified package member") from None
                stream = archive.extractfile(member)
                if stream is None:
                    raise BundleError("cannot read a package member")
                digest = hashlib.sha256()
                copied = 0
                if _POSIX:
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as out:
                    while chunk := stream.read(CHUNK_SIZE):
                        out.write(chunk)
                        digest.update(chunk)
                        copied += len(chunk)
                if copied != member.size or digest.hexdigest() != entry["sha256"]:
                    raise BundleError(
                        "package checksum mismatch: file is corrupted or incomplete"
                    )
                seen.add(name)
        if seen != set(expected):
            raise BundleError("package is missing files listed in its manifest")
        return manifest
    except BundleError:
        raise
    except (tarfile.TarError, EOFError, OSError, ValueError):
        raise BundleError("package is not a readable complete tar archive") from None


def inspect_restore_target(target: str | os.PathLike[str]) -> tuple[Path, bool]:
    """Return (absolute target, existed).  Does not create anything."""
    path = Path(os.path.abspath(os.path.expanduser(os.fspath(target))))
    ensure_not_web_accessible(path)
    if _lexists(path):
        _require_private_dir(path)
        try:
            with os.scandir(path) as entries:
                if next(entries, None) is not None:
                    raise BundleError(
                        "restore target is not empty; refusing to touch existing data"
                    )
        except OSError:
            raise BundleError("cannot inspect restore target") from None
        return path, True
    ancestor = path.parent
    while not _lexists(ancestor):
        if ancestor.parent == ancestor:
            raise BundleError("restore target has no existing ancestor directory")
        ancestor = ancestor.parent
    if not ancestor.is_dir():
        raise BundleError("restore target has a non-directory ancestor")
    return path, False


def create_restore_target(target: Path, existed: bool) -> None:
    if existed:
        _require_private_dir(target)
        return
    ensure_private_dirs(target.parent)
    make_private_dir(target)


def cleanup_restore_target(target: Path, existed: bool) -> None:
    """Best-effort cleanup of a target that was empty/nonexistent before restore."""
    if not _lexists(target):
        return
    if target.is_dir() and not target.is_symlink():
        for entry in os.scandir(target):
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(path)
            else:
                path.unlink()
        if not existed:
            target.rmdir()


def publish_configuration(payload: Path, manifest: dict, target: Path) -> int:
    """Copy verified whitelisted files into a private recovery tree."""
    count = 0
    for item in manifest["configuration"]:
        rel = item["path"]
        member = f"configuration/{item['category']}/{rel}"
        src = _payload_file(payload, member)
        root = target / "configuration" / item["category"]
        dst = root.joinpath(*rel.split("/"))
        try:
            dst.relative_to(root)
        except ValueError:
            raise BundleError("configuration path escapes its recovery directory") from None
        ensure_private_dirs(dst.parent)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(dst, flags, 0o600)
            if _POSIX:
                os.fchmod(fd, 0o600)
            with src.open("rb") as source, os.fdopen(fd, "wb") as out:
                shutil.copyfileobj(source, out, CHUNK_SIZE)
        except OSError:
            raise BundleError("cannot publish restored configuration into target") from None
        count += 1
    return count


def enforce_private_tree(root: Path) -> None:
    """All restored staging directories/files are owner-only, even if native umask was loose."""
    if not _POSIX:
        return
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        base = Path(current)
        st = base.lstat()
        if not stat.S_ISDIR(st.st_mode):
            raise BundleError("restored tree contains an unexpected link or special file")
        if base != root and stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(base, 0o700)
        for name in dirs:
            path = base / name
            child = path.lstat()
            if not stat.S_ISDIR(child.st_mode):
                raise BundleError("restored tree contains an unexpected link")
            os.chmod(path, 0o700)
        for name in files:
            path = base / name
            child = path.lstat()
            if not stat.S_ISREG(child.st_mode):
                raise BundleError("restored tree contains an unexpected link or special file")
            os.chmod(path, 0o600)
