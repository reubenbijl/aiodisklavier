"""Exercise the optional YouTube player without YouTube, FFmpeg or a piano."""

from __future__ import annotations

import asyncio
import io
import subprocess
import sys
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from aiodisklavier import DisklavierError, DisklavierShare, _cli_guard, _youtube

from .conftest import CURRENT_INFO_PAYLOAD, MASTER_PAYLOAD, dumps

VIDEO = "https://www.youtube.com/watch?v=abcdefghijk"
NAME = "Song-abcdefghijk"
REMOTE = f"YouTube/{NAME}-ba451247dcf0.wav"
WAV = {"codec_name": "pcm_s16le", "sample_rate": "44100", "channels": 2}
ROW = {
    "pfix": "f",
    "song_id": "12",
    "song_title": NAME,
    "audio_path": f"FromToPC/{REMOTE}",
    "midi_path": "",
    "format": "WAV",
    "length": "174000",
}


@pytest.fixture
def media(monkeypatch):
    """Stand in for the three external programs, including their on-disk results."""
    monkeypatch.setattr(_youtube, "find_spec", lambda name: True)
    calls = []

    def run(command, *, check, cwd=None, stdout=None) -> subprocess.CompletedProcess:
        assert check
        calls.append(command)
        if command[0] == sys.executable:
            assert cwd is not None
            (cwd / f"{NAME}.webm").write_bytes(b"opus")
        elif command[0] == "ffprobe":
            assert stdout == subprocess.PIPE
            body = {"streams": [{"codec_name": "opus"}], "format": {"duration": "174"}}
            return subprocess.CompletedProcess(command, 0, stdout=dumps(body))
        else:
            assert command[0] == "ffmpeg"
            Path(command[-1]).write_bytes(b"converted")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def test_url_and_search(tmp_path, media):
    """Route URL, playlist context and literal search terms to one video."""
    assert _youtube._target(VIDEO + "&list=playlist#t=37") == VIDEO
    short = "https://youtu.be/abcdefghijk"
    assert _youtube._target(short + "?t=30") == short
    assert _youtube._target("youtu.be/abcdefghijk") == short
    with pytest.raises(ValueError, match="YouTube"):
        _youtube._target("https://example.net/watch?v=abcdefghijk")
    query = "artist & title; --exec something"
    _youtube._download(query, tmp_path)
    command = media[0]
    assert command[:3] == [sys.executable, "-m", "yt_dlp"]
    assert command[-2:] == ["--", f"ytsearch1:{query}"]
    assert "--ignore-config" in command
    assert "--no-playlist" in command
    assert "--playlist-end=1" in command
    assert "--match-filters=!is_live" in command
    assert "--format=ba[ext=mp3]/ba[ext=wav]/ba/b" in command


def test_missing_extra_and_no_results(monkeypatch, tmp_path):
    """A missing extra or a skipped live result cannot reach the piano."""
    monkeypatch.setattr(_youtube, "find_spec", lambda name: None)
    with pytest.raises(DisklavierError, match=r"aiodisklavier\[youtube\]"):
        _youtube._download(VIDEO, tmp_path)
    monkeypatch.setattr(_youtube, "find_spec", lambda name: True)
    monkeypatch.setattr(subprocess, "run", Mock())
    with pytest.raises(DisklavierError, match="one recording"):
        _youtube._download("not found", tmp_path)


def test_native_formats_and_unusable_media(monkeypatch, tmp_path):
    """Pass through compatible files. Stop before conversion for unusable input."""
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    wav = tmp_path / "input.wav"
    mp3 = tmp_path / "input.mp3"
    run.return_value.stdout = dumps({"streams": [WAV]})
    assert _youtube._prepare(wav) == wav
    run.return_value.stdout = dumps({"streams": [{"codec_name": "mp3"}]})
    assert _youtube._prepare(mp3) == mp3
    run.return_value.stdout = dumps({"streams": []})
    with pytest.raises(DisklavierError, match="no audio"):
        _youtube._prepare(wav)
    run.return_value.stdout = dumps(
        {"streams": [{**WAV, "channels": 1}], "format": {"duration": "40000"}}
    )
    with pytest.raises(DisklavierError, match="too long"):
        _youtube._prepare(wav)
    run.return_value.stdout = dumps(
        {"streams": [{"codec_name": "opus"}], "format": {"duration": "N/A"}}
    )
    with pytest.raises(DisklavierError, match="Unknown duration"):
        _youtube._prepare(wav)
    assert all(call.args[0][0] == "ffprobe" for call in run.call_args_list)


def test_mono_preserves_level(monkeypatch, tmp_path):
    """Copy the mono channel unchanged to both speakers."""
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    run.return_value.stdout = dumps(
        {"streams": [{**WAV, "channels": 1}], "format": {"duration": "15"}}
    )
    _youtube._prepare(tmp_path / "mono.wav")
    convert = run.call_args.args[0]
    assert convert[convert.index("-af") + 1] == "pan=stereo|c0=c0|c1=c0"


@pytest.fixture
def player(server, fake_piano, smb_server, tmp_path, monkeypatch, capsys, media):
    """Invoke the installed entry function against the HTTP and SMB fakes."""
    monkeypatch.setenv("DISKLAVIER_HOST", server.host)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(_cli_guard, "LOAD_SETTLE", 0)
    monkeypatch.setattr(
        _youtube,
        "DisklavierShare",
        partial(DisklavierShare, connection_factory=smb_server.backend),
    )
    master = {**MASTER_PAYLOAD, "apictrl": {"update_window": "1234"}}

    def refresh() -> None:
        fake_piano.master_body = dumps(master)

    def play(command) -> None:
        assert command == "play_single_song"
        fake_piano.current_body = dumps(
            {
                **CURRENT_INFO_PAYLOAD,
                "playback_status": "play",
                "song_title": NAME,
                "song_length": "174000",
            }
        )
        master["seq"] = {"song_pfix": "f", "song_id": "12"}
        refresh()

    def update_after_reindex() -> None:
        if any(r.path == "/ctrl/setRefreshDB.php" for r in fake_piano.requests):
            refresh()

    fake_piano.on_master = update_after_reindex
    fake_piano.on_command = play
    fake_piano.song_db_body = dumps({"song": {"f12": ROW}})

    async def invoke(query=VIDEO, *, yes=True, code=0) -> tuple[str, str]:
        argv = ["--port", str(server.port)]
        if yes:
            argv.append("--yes")
        argv.append(query)
        result = await asyncio.to_thread(_youtube.main, argv)
        out, err = capsys.readouterr()
        assert result == code, (out, err)
        return out, err

    return invoke


async def test_play_video(player, media, fake_piano, smb_server):
    """Convert without gain changes, publish once, reindex and play exactly one ID."""
    out, _ = await player()
    assert NAME in out
    download, _, convert = media
    assert download[-1] == VIDEO
    assert convert[convert.index("-ar") : -1] == [
        "-ar",
        "44100",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        "-bitexact",
    ]
    assert "-af" not in convert
    assert not await asyncio.to_thread(Path(convert[-1]).exists)
    assert smb_server.nodes[REMOTE].data == b"converted"
    assert [
        path.endswith(".part") for op, path in smb_server.calls if op == "store"
    ] == [True]
    writes = [
        request.path
        for request in fake_piano.requests
        if request.path.startswith("/ctrl/set")
        or request.command not in {None, "current_info"}
    ]
    assert writes == ["/ctrl/setRefreshDB.php", "/api/1.0/play_single_song"]
    assert fake_piano.last_command("play_single_song").query == {
        "group": "pc_sharing_folder",
        "id": "12",
    }


async def test_already_indexed(player, fake_piano, smb_server):
    """A matching copy needs neither another upload nor a reindex."""
    smb_server.add_file(REMOTE, b"converted")
    fake_piano.on_master = None
    fake_piano.master_body = dumps(
        {**MASTER_PAYLOAD, "apictrl": {"update_window": "1234"}}
    )
    await player("artist title")
    assert not any(op == "store" for op, _ in smb_server.calls)
    assert not any(r.path == "/ctrl/setRefreshDB.php" for r in fake_piano.requests)


async def test_existing_collision(player, smb_server):
    """Even a different file of identical length must survive untouched."""
    smb_server.add_file(REMOTE, b"different")
    _, err = await player(code=1)
    assert "different file" in err
    assert smb_server.nodes[REMOTE].data == b"different"


async def test_partial_cleanup(share, smb_server, tmp_path, monkeypatch):
    """A short transfer or a racing writer must not publish the partial file."""
    local = tmp_path / "input.wav"
    local.write_bytes(b"audio")
    store = smb_server.store_file

    def incomplete(path, handle) -> int:
        store(path, handle)
        return 2

    monkeypatch.setattr(smb_server, "store_file", incomplete)
    with pytest.raises(DisklavierError, match="Incomplete"):
        await _youtube._upload(share, local, REMOTE)

    def race(path, handle) -> int:
        smb_server.add_file(REMOTE, b"someone else's")
        return store(path, handle)

    monkeypatch.setattr(smb_server, "store_file", race)
    with pytest.raises(DisklavierError, match="Another upload"):
        await _youtube._upload(share, local, REMOTE)
    assert smb_server.nodes[REMOTE].data == b"someone else's"
    assert not any(path.endswith(".part") for path in smb_server.nodes)


async def test_unsafe_index(player, fake_piano):
    """Reject paired MIDI and ambiguous paths before requesting playback."""
    fake_piano.song_db_body = dumps({"song": {"f12": {**ROW, "midi_path": "Song.mid"}}})
    _, err = await player(code=1)
    assert "audio-only" in err
    fake_piano.song_db_body = dumps(
        {"song": {"f12": ROW, "f13": {**ROW, "song_id": "13"}}}
    )
    _, err = await player(code=1)
    assert "unique" in err
    assert not any(r.command == "play_single_song" for r in fake_piano.requests)


async def test_not_indexed(player, fake_piano, smb_server):
    """A previous upload may still need indexing. Never fall back to a title match."""
    smb_server.add_file(REMOTE, b"converted")
    fake_piano.song_db_body = dumps({"song": {"f12": {**ROW, "audio_path": "other"}}})
    _, err = await player(code=1)
    assert "did not index" in err
    assert any(r.path == "/ctrl/setRefreshDB.php" for r in fake_piano.requests)


async def test_changed_stamp(player, fake_piano, smb_server):
    """A stale song ID must not be sent to the sequencer."""
    smb_server.add_file(REMOTE, b"converted")
    fake_piano.on_master = lambda: setattr(
        fake_piano, "master_body", dumps({"apictrl": {"update_window": "4444"}})
    )
    _, err = await player(code=1)
    assert "stable library" in err
    assert not any(r.command == "play_single_song" for r in fake_piano.requests)


async def test_radio_and_ignored_play(player, fake_piano, smb_server):
    """Do not interrupt radio or retry a silently ignored selection."""
    fake_piano.start_radio()
    _, err = await player(code=1)
    assert "Radio" in err
    assert not smb_server.calls
    fake_piano.stop_radio()
    fake_piano.on_command = None
    _, err = await player(code=1)
    assert "did not confirm" in err
    assert sum(r.command == "play_single_song" for r in fake_piano.requests) == 1


async def test_declined(player, fake_piano, media, monkeypatch):
    """A pipe cannot consent. An interactive user sees the selection before deciding."""
    answer = io.StringIO("no\n")
    monkeypatch.setattr(sys, "stdin", answer)
    _, err = await player(yes=False, code=1)
    assert "--yes" in err
    assert media == []
    monkeypatch.setattr(answer, "isatty", lambda: True)
    out, err = await player(yes=False, code=1)
    assert NAME in out
    assert "Cancelled" in err
    assert not fake_piano.requests


def test_usage_and_failures(monkeypatch, capsys):
    """Report usage, failed programs and interruption with shell status codes."""
    monkeypatch.delenv("DISKLAVIER_HOST", raising=False)
    with pytest.raises(SystemExit):
        _youtube.main(["query"])
    monkeypatch.setattr(_youtube, "find_spec", lambda name: True)
    run = Mock(side_effect=subprocess.CalledProcessError(1, [sys.executable]))
    monkeypatch.setattr(subprocess, "run", run)
    args = ["--host", "piano.local", "--yes", "query"]
    assert _youtube.main(args) == 1
    assert "yt-dlp failed" in capsys.readouterr().err
    run.side_effect = FileNotFoundError(2, "not found", "ffprobe")
    assert _youtube.main(args) == 1
    assert "FFmpeg" in capsys.readouterr().err
    run.side_effect = KeyboardInterrupt
    assert _youtube.main(args) == 130
