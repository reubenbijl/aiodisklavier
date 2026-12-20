"""Command grammar and local validation for the console script."""

from __future__ import annotations

import argparse
import math
import os
import re
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .const import (
    DEFAULT_PORT,
    NOTIFY_WAIT_TIMEOUT,
    SHARE_PC_SHARING,
    SMB_GUEST_USER,
    SMB_PORT,
    Genre,
    GenreSelect,
    PlaylistGroup,
    RepeatMode,
    SongGroup,
)

SONGS = {
    "built-in": SongGroup.BUILT_IN_SONGS,
    "built-in-playlist": SongGroup.BUILT_IN_PLAYLIST,
    "my-songs": SongGroup.MY_SONGS,
    "recordings": SongGroup.MY_RECORDINGS,
    "shared": SongGroup.PC_SHARING_FOLDER,
    "downloaded": SongGroup.DOWNLOADED_SONGS,
}
PLAYLISTS = {"demo": PlaylistGroup.DEMO_PLAYLIST, "user": PlaylistGroup.PLAYLISTS}
REPEAT = {mode.value.replace("_", "-"): mode for mode in RepeatMode}
GENRES = {genre.value.replace("_", "-"): genre for genre in Genre}

TRANSPORT = {
    "pause": "Pause playback",
    "stop": "Stop and rewind",
    "toggle": "Play or pause",
    "next": "Advance to the next song",
    "prev": "Go back one song",
    "restart": "Restart the current song",
    "seek": "Seek to seconds or MM:SS, with optional milliseconds",
}
RADIO_WARNING = "Fetching channels can stop playback or rewind a paused song."


def _seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("expected a positive number of seconds")
    return seconds


def _position(value: str) -> int:
    if not re.fullmatch(r"(?:[0-9]+:[0-5][0-9]|[0-9]+)(?:\.[0-9]{1,3})?", value):
        raise argparse.ArgumentTypeError("expected seconds or MM:SS (e.g. 1:30.5)")
    whole, _, fraction = value.partition(".")
    minutes, _, seconds = whole.rpartition(":")
    return (int(minutes or 0) * 60 + int(seconds)) * 1000 + int(fraction.ljust(3, "0"))


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("expected a port from 1 to 65535")
    return port


def _volume(value: str) -> int:
    volume = int(value)
    if not 0 <= volume <= 100:
        raise argparse.ArgumentTypeError("expected a volume from 0 to 100")
    return volume


def _identifier(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative ID")
    return number


def _selectors(parser: argparse.ArgumentParser, command: str) -> None:
    choices = parser.add_subparsers(dest="kind", required=command != "play")
    song = choices.add_parser("song", help="Select by library and ID")
    song.add_argument("group", choices=SONGS)
    song.add_argument("id", type=_identifier)
    title = choices.add_parser("title", help="Let the piano choose its best match")
    title.add_argument("query")
    if command == "notify":
        for selector in (song, title):
            selector.add_argument("--volume", type=_volume, help="Temporary volume")
            selector.add_argument(
                "--no-restore", action="store_true", help="Leave previous playback off"
            )
            selector.add_argument(
                "--wait-timeout",
                type=_seconds,
                default=NOTIFY_WAIT_TIMEOUT,
                help="Seconds before restoring",
            )
        return
    if command == "play":
        for selector in (song, title):
            selector.add_argument(
                "--single", action="store_true", help="Stop after one song"
            )
    for kind in ("album", "playlist", "item"):
        selector = choices.add_parser(kind, help=f"Select {kind} by group and ID")
        selector.add_argument("group", choices=SONGS if kind == "album" else PLAYLISTS)
        selector.add_argument("id", type=_identifier)
    genre = choices.add_parser("genre", help="Select a built-in genre")
    genre.add_argument("genre", choices=GENRES)
    genre.add_argument("--select", choices=list(GenreSelect), default="top")


def _share(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--share",
        default=SHARE_PC_SHARING,
        help="SMB share (default: PC Sharing Folder)",
    )
    parser.add_argument("--smb-port", type=_port, default=SMB_PORT)
    parser.add_argument("--username", default=SMB_GUEST_USER)
    parser.add_argument(
        "--ask-password",
        action="store_true",
        help="Prompt privately for an SMB password",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="List available shares")
    ls = actions.add_parser("ls", help="List a directory")
    ls.add_argument("path", nargs="?", default="")
    ls.add_argument("-r", "--recursive", action="store_true")
    for name, help_text in (
        ("stat", "Show file or directory details"),
        ("exists", "Exit 1 if a path is missing"),
        ("mkdir", "Create directories including parents"),
        ("rmdir", "Remove an empty directory"),
        ("rm", "Delete a file or directory tree"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("path")
        if name == "rm":
            action.add_argument("-r", "--recursive", action="store_true")
    get = actions.add_parser("get", help="Download a file")
    get.add_argument("remote")
    get.add_argument("local", type=Path)
    put = actions.add_parser("put", help="Upload a file, replacing any existing copy")
    put.add_argument("local", type=Path)
    put.add_argument("remote")
    mv = actions.add_parser("mv", help="Rename or move a file or directory")
    mv.add_argument("source")
    mv.add_argument("destination")
    sync = actions.add_parser(
        "sync", allow_abbrev=False, help="Preview or apply a local directory mirror"
    )
    sync.add_argument("local", type=Path)
    sync.add_argument("remote", nargs="?", default="")
    sync.add_argument(
        "--apply", action="store_true", help="Write changes (default: preview)"
    )
    sync.add_argument(
        "--prune",
        action="store_true",
        help="Delete remote entries absent from the filtered source, including excluded files",
    )
    sync.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Extra exclusion, repeatable",
    )
    files = sync.add_mutually_exclusive_group()
    files.add_argument(
        "--suffix", action="append", help="File extension to include, repeatable"
    )
    files.add_argument(
        "--all-files", action="store_true", help="Include non-musical files"
    )
    sync.add_argument(
        "--continue-on-error",
        action="store_true",
        help="Continue after an upload fails",
    )


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse one command without contacting the piano."""
    parser = argparse.ArgumentParser(
        prog="aiodisklavier",
        allow_abbrev=False,
        description="Control a Disklavier ENSPIRE. Put global options before the command.",
        epilog="Try 'aiodisklavier status' or 'aiodisklavier play --help'.",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("DISKLAVIER_HOST"),
        help="Piano hostname or IP (default: DISKLAVIER_HOST)",
    )
    parser.add_argument("--port", type=_port, default=DEFAULT_PORT, help="HTTP port")
    parser.add_argument(
        "--timeout", type=_seconds, help="Timeout per request in seconds"
    )
    parser.add_argument("--json", action="store_true", help="Print JSON on stdout")
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "--quiet", action="store_true", help="Suppress progress and acknowledgements"
    )
    verbosity.add_argument(
        "--verbose", action="store_true", help="Show diagnostics on stderr"
    )
    parser.add_argument(
        "--yes", action="store_true", help="Confirm changes, sound and disruptive reads"
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("info", help="Show identity and firmware")
    status = commands.add_parser(
        "status", help="Show current playback and piano settings"
    )
    status.add_argument(
        "--extended",
        action="store_true",
        help="Include repeat, tempo and library details",
    )
    probe = commands.add_parser("probe", help="Prepare a redacted diagnostic report")
    probe.add_argument("--no-share", action="store_true", help="Skip SMB diagnostics")
    _selectors(
        commands.add_parser(
            "play",
            help="Resume or play a selection",
            description="Resume playback with no arguments, or play a selection.",
        ),
        "play",
    )
    _selectors(
        commands.add_parser("cue", help="Load a selection without starting it"), "cue"
    )
    for name, help_text in TRANSPORT.items():
        control = commands.add_parser(name, help=help_text)
        if name == "seek":
            control.add_argument("position", type=_position)
    volume = commands.add_parser("volume", help="Show or set volume (0..100, up, down)")
    volume.add_argument("value", nargs="?", metavar="LEVEL|up|down")
    for name, values in (
        ("power", ["on", "off"]),
        ("mode", ["acoustic", "quiet"]),
        ("repeat", list(REPEAT)),
    ):
        setting = commands.add_parser(name, help=f"Show or set {name}")
        setting.add_argument("value", nargs="?", choices=values)
    search = commands.add_parser(
        "search", help="Find songs and playlists without playing them"
    )
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--radio", action="store_true", help=RADIO_WARNING)
    songs = commands.add_parser("songs", help="List songs in a library or album")
    songs.add_argument("group", choices=SONGS)
    songs.add_argument("--album", type=_identifier)
    commands.add_parser("albums", help="List albums").add_argument(
        "group", choices=SONGS
    )
    commands.add_parser("playlists", help="List playlists").add_argument(
        "group", choices=PLAYLISTS
    )
    items = commands.add_parser("items", help="List items in a playlist")
    items.add_argument("group", choices=PLAYLISTS)
    items.add_argument("id", type=_identifier)
    library = commands.add_parser(
        "library", help="Look up, export or refresh the library"
    )
    database = library.add_subparsers(dest="action", required=True)
    lookup = database.add_parser(
        "lookup", help="Look up a song by database prefix and ID"
    )
    lookup.add_argument("prefix")
    lookup.add_argument("id", type=_identifier)
    database.add_parser("dump", help="Export private song and album metadata")
    database.add_parser("refresh", help="Reindex shared music and wait for new IDs")
    radio = commands.add_parser("radio", help="Control DisklavierRadio")
    channels = radio.add_subparsers(dest="action", required=True)
    channels.add_parser("list", help=RADIO_WARNING, description=RADIO_WARNING)
    channels.add_parser("play", help="Start a channel").add_argument(
        "id", type=_identifier
    )
    channels.add_parser("stop", help="Leave radio mode")
    _selectors(
        commands.add_parser("notify", help="Play once and restore previous playback"),
        "notify",
    )
    commands.add_parser("test-chord", help="Sound a fixed C major chord for one second")
    _share(commands.add_parser("share", help="Browse and transfer files over SMB"))

    args = parser.parse_args(argv)
    if not args.host:
        parser.error("provide --host or set DISKLAVIER_HOST")
    if args.command == "volume" and args.value not in (None, "up", "down"):
        try:
            args.value = _volume(args.value)
        except (ValueError, argparse.ArgumentTypeError):
            parser.error("volume must be 0..100, up or down")
    if args.command == "search" and args.limit < 1:
        parser.error("--limit must be positive")
    return args
