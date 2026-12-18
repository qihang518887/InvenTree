"""Command line entry point for private stockroom backup bundles."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

from . import FORMAT
from .archive import (
    CATEGORIES,
    MEDIA_MEMBER,
    BundleError,
    _POSIX,
    _payload_file,
    build_manifest,
    cleanup_restore_target,
    create_restore_target,
    enforce_private_tree,
    inspect_restore_target,
    parse_include,
    prepare_output_destination,
    publish_configuration,
    read_package,
    snapshot_configuration,
    snapshot_pack_input,
    validate_staged_payload,
    write_package,
)
from .native import (
    database_is_empty,
    find_manage_py,
    native_backup,
    native_restore_database,
    native_restore_media,
)

WARNING = (
    "WARNING: this package is NOT encrypted. SHA-256 detects accidental "
    "corruption only, not deliberate tampering. Restore trusted packages only. "
    "Store off-host copies in protected storage with access controls."
)


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="CATEGORY=SOURCE",
        help=(
            "explicit regular file or directory to whitelist; repeatable; "
            "CATEGORY is application, secret, or deployment"
        ),
    )
    parser.add_argument(
        "--output",
        required=True,
        help="new package file in an existing or creatable private 0700 directory",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stockroom-backup",
        description=(
            "Private unencrypted offline backup bundles for stockroom "
            "application configuration, secrets, deployment files, database and media."
        ),
    )
    parser.add_argument(
        "--manage-py",
        metavar="PATH",
        help=(
            "InvenTree manage.py for native backup/restore; defaults to "
            "STOCKROOM_BACKUP_MANAGE_PY, INVENTREE_BACKEND_DIR, or this checkout"
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser(
        "backup",
        help="run native dbbackup+mediabackup once and stream them plus whitelisted files",
    )
    _add_common(backup)
    pack = commands.add_parser(
        "pack",
        help="offline: wrap explicitly selected same-batch native artifacts and whitelisted files",
    )
    _add_common(pack)
    pack.add_argument("--database", required=True, help="native gzip database dump")
    pack.add_argument(
        "--media",
        required=True,
        help="native gzip media tar from the same quiesced native backup run",
    )
    restore = commands.add_parser(
        "restore",
        help="verify package, require an empty DB and empty private target, then restore natively",
    )
    restore.add_argument("--package", required=True, help="trusted bundle to restore")
    restore.add_argument(
        "--target-database",
        required=True,
        help="exact configured target database name; must be a new, empty, exclusive recovery database",
    )
    restore.add_argument(
        "--target-dir",
        required=True,
        help="nonexistent or existing empty private 0700 recovery directory",
    )
    return parser


def _private_workdir():
    work = Path(tempfile.mkdtemp(prefix="stockroom-backup-"))
    if _POSIX:
        os.chmod(work, 0o700)
    return work


def _remove_workdir(work: Path) -> None:
    # Recursive cleanup only of our random mkdtemp directory.
    shutil.rmtree(work)


def _cleanup_failed(work: Path) -> bool:
    """Best-effort cleanup which must never mask the primary backup/restore alert."""
    try:
        _remove_workdir(work)
        return False
    except OSError:
        return True


def run_backup(args) -> None:
    if not args.include:
        raise BundleError(
            "at least one explicit --include CATEGORY=SOURCE is required; "
            "nothing is collected implicitly"
        )
    for value in args.include:
        parse_include(value)
    dest = prepare_output_destination(args.output)
    manage_py = None
    if args.command == "backup":
        manage_py = find_manage_py(args.manage_py)
    database = getattr(args, "database", None)
    media = getattr(args, "media", None)
    work = _private_workdir()
    try:
        payload = work / "payload"
        os.mkdir(payload, 0o700)
        if args.command == "backup":
            native_backup(manage_py, payload, work)
        else:
            snapshot_pack_input(Path(database), Path(media), payload)
        validate_staged_payload(payload)
        configuration = snapshot_configuration(args.include, payload, work)
        manifest = build_manifest(payload, configuration)
        write_package(payload, manifest, dest)
    except BaseException as exc:
        cleanup_failed = _cleanup_failed(work)
        if not cleanup_failed:
            raise
        detail = str(exc) if isinstance(exc, BundleError) else type(exc).__name__
        raise BundleError(
            f"{detail}. Additionally, deletion of the private staging directory "
            "was incomplete; inspect and remove it manually."
        ) from None
    else:
        if _cleanup_failed(work):
            raise BundleError(
                f"package was created at {dest}, but deletion of the private staging "
                "directory was incomplete; inspect and remove it manually."
            )
    print(
        f"created {FORMAT} package: {dest} (native database+metadata+media, "
        f"{len(configuration)} whitelisted file(s))"
    )
    print(WARNING, file=sys.stderr)
    if args.command == "pack":
        print(
            "NOTE: pack treats the explicitly selected native database dump and media "
            "archive as one same-batch run. Upstream provides no shared batch token, "
            "so selecting artifacts from one write-quiesced native backup is your responsibility.",
            file=sys.stderr,
        )


def run_restore(args) -> None:
    print(WARNING, file=sys.stderr)
    if not isinstance(args.target_database, str) or not args.target_database.strip():
        raise BundleError("--target-database must be a non-empty database name")
    target, existed = inspect_restore_target(args.target_dir)
    manage_py = find_manage_py(args.manage_py)
    package = Path(os.path.abspath(os.path.expanduser(args.package)))
    work = _private_workdir()
    target_created = False
    try:
        payload = work / "payload"
        os.mkdir(payload, 0o700)
        manifest = read_package(package, payload)
        validate_staged_payload(payload)
        database_is_empty(manage_py, work, args.target_database)
        create_restore_target(target, existed)
        target_created = True
        database_restore_started = False
        database_restore_completed = False
        try:
            database_restore_started = True
            native_restore_database(manage_py, payload, work)
            database_restore_completed = True
            native_restore_media(manage_py, payload, work, target)
            config_count = publish_configuration(payload, manifest, target)
            enforce_private_tree(target)
        except BaseException as exc:
            cleanup_failed = False
            try:
                cleanup_restore_target(target, existed)
            except OSError:
                cleanup_failed = True
            if isinstance(exc, BundleError):
                detail = str(exc)
            elif isinstance(exc, KeyboardInterrupt):
                detail = "restore interrupted"
            else:
                detail = f"restore step failed ({type(exc).__name__})"
            if database_restore_completed:
                database_status = (
                    "native database restore had already completed, so the target "
                    "database now contains restored data; it was NOT automatically "
                    "cleared or rolled back"
                )
            elif database_restore_started:
                database_status = (
                    "native database restore started but did not complete; the target "
                    "database may contain partially imported data or may have rolled "
                    "back. It was NOT automatically cleared; inspect it and recreate "
                    "a fresh empty database explicitly before retrying"
                )
            else:
                database_status = "the target database was not modified by restore"
            directory_status = (
                "cleanup of the private recovery directory was incomplete; inspect it manually"
                if cleanup_failed
                else "incomplete restored files in the private recovery directory were cleaned up"
            )
            raise BundleError(
                f"{detail}. Database status: {database_status}. "
                f"Recovery directory status: {directory_status}."
            ) from None
    except BaseException as exc:
        if _cleanup_failed(work):
            if isinstance(exc, BundleError):
                raise BundleError(
                    f"{exc} Additionally, deletion of the private staging directory "
                    "was incomplete; inspect it manually before retrying."
                ) from None
            raise BundleError(
                f"restore failed ({type(exc).__name__}) and deletion of the private "
                "staging directory was also incomplete; inspect both before retrying."
            ) from None
        raise
    else:
        if _cleanup_failed(work):
            raise BundleError(
                "native restore and recovery-directory publishing completed, but deletion "
                "of the private staging directory was incomplete; inspect and remove it manually."
            )
    if not target_created:
        raise BundleError("restore target was not created")
    print(
        f"native database restore completed for target database: {args.target_database}"
    )
    print(
        f"native media restored and {config_count} whitelisted file(s) published "
        f"in private recovery directory: {target} (configuration/ holds restored files)"
    )
    print(
        "Recovery is not atomic across database and files; review restored settings "
        "and start a fresh application instance only after validation."
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    old_umask = None
    if hasattr(os, "umask"):
        old_umask = os.umask(0o077)
    try:
        if args.command in ("backup", "pack"):
            run_backup(args)
        else:
            run_restore(args)
        return 0
    except BundleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    except OSError as exc:
        # Do not echo file contents or captured native output.  errno/name is
        # enough for an operator to investigate permissions or disk capacity.
        print(
            f"error: filesystem operation failed ({type(exc).__name__}, errno={exc.errno})",
            file=sys.stderr,
        )
        return 1
    finally:
        if old_umask is not None:
            os.umask(old_umask)


if __name__ == "__main__":
    raise SystemExit(main())
