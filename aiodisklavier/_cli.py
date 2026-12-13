"""One-shot Disklavier console commands. The module entry point remains the probe."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

import aiohttp

from . import _cli_share
from ._cli_args import GENRES, PLAYLISTS, RADIO_WARNING, REPEAT, SONGS, TRANSPORT, parse
from ._cli_guard import GuardedPiano
from ._probe import probe
from .client import Disklavier
from .const import DEFAULT_TIMEOUT, GenreSelect, QuietMode
from .exceptions import DisklavierError
from .models import SearchResult

_SETTINGS = {"power", "volume", "mode", "repeat"}
_GROUP_NAMES: dict[str, str] = {
    value: key for key, value in (SONGS | PLAYLISTS).items()
}


def _warning(args: argparse.Namespace) -> str | None:
    match args.command:
        case "share":
            return _cli_share.warning(args)
        case "search":
            return RADIO_WARNING if args.radio else None
        case "radio":
            if args.action == "list":
                return RADIO_WARNING
            return "Change radio playback. Starting a channel contacts Yamaha and makes sound."
        case "library":
            return (
                "Reindex shared music. Song IDs may change."
                if args.action == "refresh"
                else None
            )
        case "notify":
            return "Play once, possibly interrupting and reconnecting Yamaha radio. Check the volume."
        case "play" | "test-chord" | "next" | "prev" | "toggle" | "restart":
            return "This can move keys and make sound. Check that the volume is low."
        case "pause" | "stop" | "seek" | "cue":
            return "Change the current playback or selection."
        case _:
            if args.command in _SETTINGS and args.value is not None:
                return f"Change {args.command} to {args.value}."
            return None


def _confirm(args: argparse.Namespace, warning: str) -> None:
    if args.yes:
        return
    if not sys.stdin.isatty():
        raise DisklavierError(f"{warning} Pass --yes before the command to confirm.")
    print(
        f"{_text(args.host)}: {_text(warning)} Continue? [y/N] ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    if sys.stdin.readline().strip().casefold() not in ("y", "yes"):
        raise DisklavierError("Cancelled.")


def _hit(hit: SearchResult) -> dict[str, object]:
    group: str | None = None
    if hit.song:
        group = hit.song.group
        identifier = hit.song.song_id
    elif hit.playlist:
        group = hit.playlist_group
        identifier = hit.playlist.playlist_id
    else:
        assert hit.channel is not None
        identifier = hit.channel.channel_id
    return {
        "type": hit.kind,
        "group": _GROUP_NAMES.get(group) if group else None,
        "id": identifier,
        "title": hit.title,
        "score": hit.score,
    }


async def _browse(piano: Disklavier, args: argparse.Namespace) -> object:
    match args.command:
        case "songs":
            group = SONGS[args.group]
            if args.album is None:
                songs = await piano.async_get_songs(group)
            else:
                songs = await piano.async_get_songs_in_album(args.album, group)
            return [asdict(song) for song in songs]
        case "albums":
            return [
                asdict(album)
                for album in await piano.async_get_albums(SONGS[args.group])
            ]
        case "playlists":
            return [
                asdict(row)
                for row in await piano.async_get_playlists(PLAYLISTS[args.group])
            ]
        case "items":
            items = await piano.async_get_playlist_items(args.id, PLAYLISTS[args.group])
            return [{"item_id": item.song_id, "title": item.title} for item in items]
        case "search":
            hits = await piano.async_search(
                args.query, limit=args.limit, include_radio=args.radio
            )
            return [_hit(hit) for hit in hits]
        case _:
            if args.action == "dump":
                return asdict(await piano.async_get_song_db())
            if args.action == "lookup":
                song = await piano.async_lookup_song(args.prefix, args.id)
                if song is None:
                    raise DisklavierError(f"No song with key {args.prefix}{args.id}")
                return asdict(song)
            await piano.async_refresh_library(wait=True)
            return None


async def _setting(
    piano: Disklavier, args: argparse.Namespace
) -> dict[str, object] | None:
    value = args.value
    if value is None:
        if args.command == "repeat":
            repeat = (await piano.async_get_master_state()).repeat
            return {"repeat": repeat.replace("_", "-") if repeat else None}
        info = await piano.async_get_current_info()
        values = {
            "power": info.power_status,
            "mode": info.quiet_status,
            "volume": info.volume,
        }
        return {args.command: values[args.command]}
    match args.command:
        case "power":
            if value == "on":
                await piano.async_turn_on()
            else:
                await piano.async_turn_off()
        case "mode":
            await piano.async_set_quiet_mode(QuietMode(value))
        case "repeat":
            await piano.async_set_repeat(REPEAT[value])
        case _:
            if value == "up":
                await piano.async_volume_up()
            elif value == "down":
                await piano.async_volume_down()
            else:
                await piano.async_set_volume(value)
    return None


async def _select(piano: Disklavier, args: argparse.Namespace) -> None:
    cue = args.command == "cue"
    single = getattr(args, "single", False)
    match args.kind:
        case None:
            await piano.async_play()
        case "song":
            await piano.async_play_song(
                args.id, SONGS[args.group], load_only=cue, single=single
            )
        case "title":
            await piano.async_play_search(args.query, load_only=cue, single=single)
        case "genre":
            await piano.async_play_genre(
                GENRES[args.genre], select=GenreSelect(args.select), load_only=cue
            )
        case "album":
            await piano.async_play_album(args.id, SONGS[args.group], load_only=cue)
        case "playlist":
            await piano.async_play_playlist(
                args.id, PLAYLISTS[args.group], load_only=cue
            )
        case _:
            await piano.async_play_playlist_item(
                args.id, PLAYLISTS[args.group], load_only=cue
            )


async def _http(piano: Disklavier, args: argparse.Namespace) -> object:
    match args.command:
        case "info":
            return asdict(await piano.async_get_static_info())
        case "status":
            current = await piano.async_get_current_info()
            state = asdict(current)
            state["is_stopped"] = current.is_stopped
            if args.extended or current.is_radio:
                state.update(asdict(await piano.async_get_master_state()))
            return state
        case "play" | "cue":
            await _select(piano, args)
        case "seek":
            await piano.async_seek(args.position)
        case "test-chord":
            await piano.async_play_test_chord()
        case "notify":
            await piano.async_notify(
                song_id=getattr(args, "id", None),
                group=SONGS[args.group] if args.kind == "song" else None,
                search_title=getattr(args, "query", None),
                volume=args.volume,
                restore=not args.no_restore,
                wait_timeout=args.wait_timeout,
            )
        case "radio":
            if args.action == "list":
                return [
                    asdict(channel)
                    for channel in await piano.async_get_radio_channels()
                ]
            if args.action == "play":
                await piano.async_play_radio(args.id)
            else:
                await piano.async_stop_radio()
        case _ if args.command in TRANSPORT:
            await {
                "pause": piano.async_pause,
                "stop": piano.async_stop,
                "toggle": piano.async_play_pause,
                "next": piano.async_next_song,
                "prev": piano.async_previous_song,
                "restart": piano.async_restart_song,
            }[args.command]()
        case _ if args.command in _SETTINGS:
            return await _setting(piano, args)
        case _:
            return await _browse(piano, args)
    return None


async def _run(args: argparse.Namespace) -> object:
    warning = _warning(args)
    if warning:
        _confirm(args, warning)
    if args.command == "share":
        return await _cli_share.run(args)
    timeout = args.timeout or DEFAULT_TIMEOUT
    async with aiohttp.ClientSession() as session:
        if args.command == "probe":
            return await probe(
                args.host,
                session,
                port=args.port,
                timeout=timeout,
                share=not args.no_share,
            )
        if warning and args.command not in {"test-chord", "power", "mode", "volume"}:
            guarded = GuardedPiano(args.host, session, port=args.port, timeout=timeout)
            guarded.notification_volume = getattr(args, "volume", None)
            result = await _http(guarded, args)
            await guarded.finish()
            return result
        piano = Disklavier(args.host, session, port=args.port, timeout=timeout)
        return await _http(piano, args)


def _duration(ms: int | None) -> str:
    if ms is None:
        return "?"
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes:02}:{seconds:02}"


def _status(state: dict[str, Any]) -> dict[str, object]:
    fields = state.copy()
    volume = fields.pop("volume")
    playback = fields.pop("playback_status")
    return {
        "power": fields.pop("power_status"),
        "mode": fields.pop("quiet_status"),
        "volume": f"{volume}/100" if volume is not None else None,
        "playback": "stopped" if fields.pop("is_stopped") else playback,
        "song": fields.pop("song_title"),
        "artist": fields.pop("song_artist"),
        "position": f"{_duration(fields.pop('position_ms'))} / {_duration(fields.pop('duration_ms'))}",
        **fields,
    }


def _text(value: object) -> str:
    if value is None:
        return "-"
    # Keep control characters from the device out of the terminal.
    return "".join(ch if ch.isprintable() else "?" for ch in str(value))


def _table(records: list[dict[str, object]]) -> None:
    keys = [key for key in records[0] if key != "score"]
    rows = [[key.upper() for key in keys]]
    rows.extend([_text(record[key]) for key in keys] for record in records)
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    for row in rows:
        cells = (cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        print("  ".join(cells).rstrip())


def _print_result(args: argparse.Namespace, result: object) -> None:
    if args.json:
        print(
            json.dumps(
                result if result is not None else {"ok": True},
                default=str,
                ensure_ascii=False,
            )
        )
    elif result is None:
        if not args.quiet:
            print("OK")
    elif isinstance(result, list):
        if result and isinstance(result[0], dict):
            _table(result)
        else:
            for entry in result:
                print(_text(entry))
    elif isinstance(result, dict):
        if args.command == "status":
            result = _status(result)
        for key, value in result.items():
            label = key.replace("_", " ").capitalize()
            if isinstance(value, dict):
                for name, row in value.items():
                    print(
                        f"{label} {_text(name)}  {json.dumps(row, ensure_ascii=False)}"
                    )
            elif isinstance(value, tuple):
                if result.get("preview"):
                    label = {
                        "uploaded": "Would upload",
                        "removed": "Would remove",
                        "directories": "Would create",
                    }.get(key, label)
                for path in value:
                    print(f"{label:<20} {_text(path)}")
            else:
                print(f"{label:<20} {_text(value)}")
    elif isinstance(result, str):
        print(result.rstrip())
    else:
        print("yes" if result else "no")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return a shell exit code."""
    args = parse(argv)
    logging.basicConfig(level=logging.WARNING)
    if args.verbose:
        logging.getLogger("aiodisklavier").setLevel(logging.DEBUG)
        print(f"{args.command} on {_text(args.host)}", file=sys.stderr)
    try:
        result = asyncio.run(_run(args))
        _print_result(args, result)
        return int(
            result is False or (isinstance(result, dict) and bool(result.get("failed")))
        )
    except KeyboardInterrupt:
        return 130
    except (DisklavierError, OSError, ValueError, EOFError) as exc:
        print(f"aiodisklavier: {_text(exc)}", file=sys.stderr)
        return 1
