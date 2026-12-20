"""File commands for the Disklavier console script."""

from __future__ import annotations

import argparse
import getpass
import math
import sys
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .const import DEFAULT_EXCLUDES, PLAYABLE_SUFFIXES, SMB_TIMEOUT
from .exceptions import DisklavierError
from .share import DisklavierShare, SyncProgress, _clean


def _target(path: str) -> str:
    """Require one literal, non-root path for an individual file operation."""
    relative = _clean(path)
    if not relative or "*" in relative or "?" in relative:
        raise DisklavierError("Specify a non-root path without wildcards.")
    return relative


def warning(args: argparse.Namespace) -> str | None:
    """Describe side effects before connecting to the share."""
    match args.action:
        case "sync":
            if not args.apply:
                return None
            target = f"{args.share}/{args.remote}"
            if args.prune:
                return (
                    f"Mirror {args.local} to {target} and DELETE remote entries "
                    "absent from the filtered source, including excluded files."
                )
            return f"Upload {args.local} to {target} and replace changed copies."
        case "get":
            if args.local.exists():
                return f"Replace the local file {args.local}."
        case "put":
            return f"Upload {args.local} to {args.share}/{_target(args.remote)}, replacing any existing copy."
        case "mv":
            return f"Move {args.share}/{_target(args.source)} to {_target(args.destination)}."
        case "mkdir":
            return f"Create {args.share}/{_target(args.path)} and any missing parents."
        case "rm" | "rmdir":
            tree = " and all its contents" if getattr(args, "recursive", False) else ""
            return f"Delete {args.share}/{_target(args.path)}{tree}."
    return None


def _progress(step: SyncProgress) -> None:
    print(f"[{step.index}/{step.total}] {step.action} {step.path!r}", file=sys.stderr)


async def _sync(share: DisklavierShare, args: argparse.Namespace) -> dict[str, object]:
    suffixes = PLAYABLE_SUFFIXES
    if args.suffix:
        suffixes = frozenset("." + ext.lstrip(".") for ext in args.suffix)
    result = await share.async_sync_directory(
        args.local,
        args.remote,
        dry_run=not args.apply,
        prune=args.prune,
        suffixes=None if args.all_files else suffixes,
        exclude=(*DEFAULT_EXCLUDES, *args.exclude),
        continue_on_error=args.continue_on_error,
        progress=None if args.quiet else _progress,
    )
    return {"preview": not args.apply, **asdict(result)}


async def run(args: argparse.Namespace) -> object:
    """Run a single SMB operation and close its connection."""
    password = ""
    if args.ask_password:
        if not sys.stdin.isatty():
            raise DisklavierError("--ask-password requires a terminal")
        password = getpass.getpass("SMB password: ")
    async with DisklavierShare(
        args.host,
        share=args.share,
        username=args.username,
        password=password,
        port=args.smb_port,
        direct_tcp=args.smb_port != 139,
        timeout=math.ceil(args.timeout or SMB_TIMEOUT),
    ) as share:
        match args.action:
            case "list":
                return await share.async_list_shares()
            case "ls":
                listing = share.async_walk if args.recursive else share.async_list
                return [asdict(entry) for entry in await listing(args.path)]
            case "stat":
                return asdict(await share.async_stat(args.path))
            case "exists":
                return await share.async_exists(args.path)
            case "mkdir":
                return await share.async_makedirs(args.path)
            case "get":
                # The library uses <name>.part. A neighbouring file with that
                # name may already belong to the user.
                args.local.parent.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=args.local.parent) as temp:
                    copy = Path(temp) / "download"
                    size = await share.async_download(args.remote, copy)
                    copy.replace(args.local)
                return {"bytes": size}
            case "put":
                return {"bytes": await share.async_upload(args.local, args.remote)}
            case "mv":
                await share.async_rename(args.source, args.destination)
            case "rm":
                if args.recursive:
                    return await share.async_delete_tree(args.path)
                await share.async_delete(args.path)
            case "rmdir":
                await share.async_remove_directory(args.path)
            case _:
                return await _sync(share, args)
    return None
