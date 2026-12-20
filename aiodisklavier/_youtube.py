"""Play one YouTube recording through the ENSPIRE's PC Sharing Folder."""

from __future__ import annotations

import argparse
import asyncio
import filecmp
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from contextlib import suppress
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import aiohttp
from yarl import URL

from ._cli import _confirm, _text
from ._cli_args import _port
from ._cli_guard import GuardedPiano
from .const import DEFAULT_PORT, PlaybackStatus, SongFormat, SongGroup
from .exceptions import DisklavierError
from .models import LibrarySong
from .share import DisklavierShare

_SHARED = SongGroup.PC_SHARING_FOLDER


def _target(query: str) -> str:
    """Keep the video in a watch link, even when it also names a playlist."""
    if query.startswith(
        ("youtu.be/", "youtube.com/", "www.youtube.com/", "music.youtube.com/")
    ):
        query = "https://" + query
    if "://" not in query:
        return f"ytsearch1:{query}"
    url = URL(query)
    host = url.host or ""
    if url.scheme not in {"http", "https"} or (
        host not in {"youtu.be", "youtube.com"} and not host.endswith(".youtube.com")
    ):
        message = "Expected a YouTube video URL or search terms."
        raise ValueError(message)
    video = url.query.get("v")
    return str(url.with_query({"v": video} if video else {}).with_fragment(None))


def _download(query: str, directory: Path) -> Path:
    if find_spec("yt_dlp") is None:
        message = "Install the YouTube extra with pip install 'aiodisklavier[youtube]'."
        raise DisklavierError(message)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-playlist",
            "--playlist-end=1",
            "--use-extractors=youtube,youtube:search",
            "--match-filters=!is_live",
            "--js-runtimes=node",
            "--restrict-filenames",
            "--output=%(title).48s-%(id)s.%(ext)s",
            "--format=ba[ext=mp3]/ba[ext=wav]/ba/b",
            "--no-progress",
            "--",
            _target(query),
        ],
        cwd=directory,
        check=True,
    )
    files = list(directory.iterdir())
    if len(files) != 1:
        message = "Expected one recording. Check the URL or search terms."
        raise DisklavierError(message)
    return files[0]


def _prepare(source: Path) -> Path:
    """Keep playable audio byte for byte. Decode other formats without a gain filter."""
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name,sample_rate,channels:format=duration",
            "-of",
            "json",
            str(source),
        ],
        stdout=subprocess.PIPE,
        check=True,
    )
    info = json.loads(probe.stdout)
    if not info.get("streams"):
        message = "The selected video has no audio."
        raise DisklavierError(message)
    stream = info["streams"][0]
    if source.suffix == ".mp3" and stream.get("codec_name") == "mp3":
        return source
    if (
        source.suffix == ".wav"
        and stream.get("codec_name") == "pcm_s16le"
        and stream.get("sample_rate") == "44100"
        and stream.get("channels") == 2
    ):
        return source

    # Classic RIFF and the piano's FAT32 stick both have a 4 GiB limit.
    try:
        seconds = float(info.get("format", {}).get("duration", 0))
    except ValueError:
        seconds = 0
    if not 0 < seconds * 44100 * 4 < 2**32 - 44:
        message = "Unknown duration or too long for a 44.1 kHz stereo WAV."
        raise DisklavierError(message)
    output = source.parent / "pcm" / source.with_suffix(".wav").name
    output.parent.mkdir()
    # FFmpeg's default mono upmix attenuates each channel by 3 dB.
    channels = []
    if stream.get("channels") == 1:
        channels = ["-af", "pan=stereo|c0=c0|c1=c0"]
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            *channels,
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            "-bitexact",
            str(output),
        ],
        check=True,
    )
    return output


def _remote_path(audio: Path) -> str:
    """Keep distinct encodings of the same video from overwriting one another."""
    with audio.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()[:12]
    return f"YouTube/{audio.stem}-{digest}{audio.suffix}"


async def _upload(share: DisklavierShare, audio: Path, remote: str) -> bool:
    """Publish a complete file, or reuse an identical recording without overwriting."""
    local = await asyncio.to_thread(audio.stat)
    if await share.async_exists(remote):
        copy = audio.parent / "existing"
        await share.async_download(remote, copy)
        if not await asyncio.to_thread(filecmp.cmp, audio, copy, shallow=False):
            message = f"A different file already exists at {remote}."
            raise DisklavierError(message)
        return False

    partial = f"YouTube/{uuid4().hex}.part"
    try:
        size = await share.async_upload(audio, partial)
        if size != local.st_size or (await share.async_stat(partial)).size != size:
            message = "Incomplete upload. The library was left unchanged."
            raise DisklavierError(message)
        if await share.async_exists(remote):
            message = f"Another upload created {remote}."
            raise DisklavierError(message)
        await share.async_rename(partial, remote)
    except BaseException:
        with suppress(DisklavierError):
            await share.async_delete(partial)
        raise
    return True


async def _lookup(piano: GuardedPiano, remote: str) -> LibrarySong | None:
    """Match the exact share path. A title search could start a MIDI song."""
    db = await piano.async_get_song_db()
    matches = [
        song
        for song in db.songs.values()
        if song.group == _SHARED and song.audio_path == f"FromToPC/{remote}"
    ]
    if not matches:
        return None
    song = matches[0]
    if (
        len(matches) != 1
        or song.midi_path != ""
        or song.format not in {SongFormat.WAV, SongFormat.MP3}
        or (song.length_ms or 0) <= 0
    ):
        message = f"Cannot verify a unique audio-only song for {remote}."
        raise DisklavierError(message)
    return song


async def _resolve(
    piano: GuardedPiano, remote: str, uploaded: bool
) -> tuple[LibrarySong, int]:
    """Reindex new or previously unindexed files and check for stale song IDs."""
    stamp = (await piano.async_get_master_state()).library_updated
    song = None if uploaded else await _lookup(piano, remote)
    if song is None:
        await piano.async_refresh_library(wait=True)
        stamp = (await piano.async_get_master_state()).library_updated
        song = await _lookup(piano, remote)
    if song is None:
        message = f"The piano did not index {remote}."
        raise DisklavierError(message)
    if stamp is None or (await piano.async_get_master_state()).library_updated != stamp:
        message = "Cannot confirm a stable library. No playback requested."
        raise DisklavierError(message)
    return song, stamp


async def _play(args: argparse.Namespace, audio: Path) -> None:
    remote = await asyncio.to_thread(_remote_path, audio)
    async with aiohttp.ClientSession() as session:
        piano = GuardedPiano(args.host, session, port=args.port)
        if (await piano.ready()).is_radio:
            message = "Stop DisklavierRadio before playing a recording."
            raise DisklavierError(message)
        print(f"Checking and copying {_text(remote)} on the piano…", flush=True)
        async with DisklavierShare(args.host, timeout=120) as share:
            uploaded = await _upload(share, audio, remote)

        song, stamp = await _resolve(piano, remote, uploaded)
        await piano.async_play_song(song.song_id, _SHARED, single=True)
        info = await piano.finish()
        state = await piano.async_get_master_state()

    if (
        info.playback_status != PlaybackStatus.PLAY
        or (info.duration_ms or 0) <= 0
        or state.song_prefix != song.prefix
        or state.song_id != song.song_id
        or state.library_updated != stamp
    ):
        message = (
            "The piano did not confirm playback. Music may still be playing. "
            "Check the piano and press Play/Pause if needed."
        )
        raise DisklavierError(message)


def main(argv: Sequence[str] | None = None) -> int:
    """Download a YouTube video or the first search result and play it once."""
    parser = argparse.ArgumentParser(
        prog="aiodisklavier-youtube",
        description="Play one YouTube recording at the piano's current volume.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("DISKLAVIER_HOST"),
        help="Piano hostname or IP (default: DISKLAVIER_HOST)",
    )
    parser.add_argument("--port", type=_port, default=DEFAULT_PORT, help="HTTP port")
    parser.add_argument(
        "--yes", action="store_true", help="Confirm upload and playback"
    )
    parser.add_argument("query", nargs="+", help="YouTube video URL or search terms")
    args = parser.parse_args(argv)
    query = " ".join(args.query).strip()
    if not args.host or not query:
        parser.error(
            "Provide --host or DISKLAVIER_HOST and a video URL or search terms."
        )
    try:
        if not args.yes and not sys.stdin.isatty():
            message = "Pass --yes to confirm upload and playback without a terminal."
            raise DisklavierError(message)
        with TemporaryDirectory() as directory:
            audio = _prepare(_download(query, Path(directory)))
            size = audio.stat().st_size / 1_000_000
            print(f"{_text(audio.name)} ({size:.1f} MB)", flush=True)
            _confirm(
                args,
                "Save this YouTube recording in the PC Sharing Folder and play it once. "
                "Reindexing may change song IDs. Playback replaces the current song "
                "and makes sound. Check the volume first.",
            )
            asyncio.run(_play(args, audio))
            print(f"Playing {_text(audio.stem)}")
    except KeyboardInterrupt:
        return 130
    except subprocess.CalledProcessError as exc:
        tool = "yt-dlp" if exc.cmd[0] == sys.executable else exc.cmd[0]
        print(f"{parser.prog}: {_text(tool)} failed.", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        hint = (
            " Check the FFmpeg installation."
            if exc.filename in {"ffmpeg", "ffprobe"}
            else ""
        )
        print(f"{parser.prog}: {_text(exc)}{hint}", file=sys.stderr)
        return 1
    except (DisklavierError, OSError, ValueError, EOFError) as exc:
        print(f"{parser.prog}: {_text(exc)}", file=sys.stderr)
        return 1
    return 0
