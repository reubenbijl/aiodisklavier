"""Exercise the console script with the same HTTP and SMB fakes as the library."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import time
from functools import partial
from types import SimpleNamespace
from typing import Never
from unittest.mock import Mock

import pytest

from aiodisklavier import DisklavierShare, _cli, _cli_guard, _cli_share
from aiodisklavier import client as client_module

from .conftest import CURRENT_INFO_PAYLOAD, MASTER_PAYLOAD, dumps, ok_envelope


@pytest.fixture
def cli(server, smb_server, tmp_path, monkeypatch, capsys):
    """Run the actual synchronous entry point without blocking the loopback server."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("DISKLAVIER_HOST", server.host)
    monkeypatch.setattr(_cli_guard, "LOAD_SETTLE", 0)
    monkeypatch.setattr(_cli_guard, "_POLL_INTERVAL", 0)
    monkeypatch.setattr(
        _cli_share,
        "DisklavierShare",
        partial(DisklavierShare, connection_factory=smb_server.backend),
    )

    async def invoke(*args: object, code=0) -> tuple[str, str]:
        argv = ["--port", str(server.port), *map(str, args)]
        status = await asyncio.to_thread(_cli.main, argv)
        out, err = capsys.readouterr()
        assert status == code, (args, out, err)
        return out, err

    return invoke


def terminal(monkeypatch, answer):
    """Give the CLI an interactive stdin."""
    stream = io.StringIO(answer)
    monkeypatch.setattr(stream, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stream)


def test_usage(monkeypatch, capsys):
    """Help needs no address. Invalid arguments stop at the parser."""
    monkeypatch.delenv("DISKLAVIER_HOST", raising=False)
    for option in ("--help", "--version"):
        with pytest.raises(SystemExit) as exit_info:
            _cli.main([option])
        assert exit_info.value.code == 0
        assert "aiodisklavier" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="2"):
        _cli.main(["status"])
    for args in (
        ["--port", "65536", "status"],
        ["--timeout", "nan", "info"],
        ["--y", "play"],
        ["volume", "101"],
        ["volume", "loud"],
        ["seek", "1:60"],
        ["cue", "song", "shared", "-1"],
        ["mode", "headphone"],
        ["repeat", "shuffle"],
        ["search", "x", "--limit", "0"],
        ["share", "sync", ".", "--app"],
        ["cue", "title", "x", "--single"],
    ):
        with pytest.raises(SystemExit, match="2"):
            _cli.main(["--host", "localhost", *args])


async def test_confirmations_before_network(cli, fake_piano, smb_server, monkeypatch):
    """A pipe cannot consent, and a negative reply never touches either API."""
    for command in (
        "play",
        "cue song shared 1",
        "power off",
        "volume 0",
        "mode quiet",
        "radio list",
        "radio play 1",
        "radio stop",
        "search abc --radio",
        "notify title abc",
        "test-chord",
        "library refresh",
        "stop",
        "share rm x",
        "share mv a b",
        "share put x y",
        "share sync . --apply",
        "share sync . --apply --prune",
    ):
        out, err = await cli(*command.split(), code=1)
        assert not out
        assert "--yes" in err
    terminal(monkeypatch, "\nyes\n")
    _, err = await cli("play", code=1)
    assert "Cancelled" in err
    assert "sound" in err
    assert not fake_piano.requests
    assert not smb_server.connects
    out, err = await cli("--json", "mode", "quiet")
    assert json.loads(out) == {"ok": True}
    assert "Continue?" in err
    assert fake_piano.last.command == "set_quiet_status"


async def test_identity_state_and_probe(cli, fake_piano, monkeypatch):
    """Only parsed fields are printed, even in extended JSON."""
    monkeypatch.setenv("DISKLAVIER_HOST", "wrong.invalid")
    out, _ = await cli("--host", "127.0.0.1", "--timeout", "2", "info")
    assert "PRO" in out
    assert "5.24.00" in out
    monkeypatch.setenv("DISKLAVIER_HOST", "127.0.0.1")
    fake_piano.master_body = dumps(
        {
            **MASTER_PAYLOAD,
            "login": {"username": "SECRET"},
            "system": {"login_passcode": "SECRET"},
            "psk": "SECRET",
        }
    )
    out, _ = await cli("status")
    assert "08:36 / 14:11" in out
    assert "100/100" in out
    assert "Metronome" not in out
    out, _ = await cli("--json", "status", "--extended")
    assert "SECRET" not in out
    assert json.loads(out)["metronome_tempo"] == 120
    fake_piano.current_body = dumps(
        {"playback_status": "pause", "playback_position": "0"}
    )
    out, _ = await cli("status")
    assert "stopped" in out
    assert "00:00 / ?" in out
    fake_piano.start_radio()
    out, _ = await cli("status")
    assert "Lullaby of Birdland" in out
    fake_piano.command_body = ok_envelope()
    out, _ = await cli("probe", "--no-share")
    assert "Identity" in out
    assert "Lullaby" not in out
    assert "SMB share" not in out
    assert not any(
        req.command == "get_radio_channel_list" for req in fake_piano.requests
    )


async def test_settings(cli, fake_piano):
    """Settings read back without flags and setters use firmware spellings."""
    for setting, expected in (
        ("volume", 100),
        ("power", "on"),
        ("mode", "acoustic"),
        ("repeat", "off"),
    ):
        out, _ = await cli("--json", setting)
        assert json.loads(out) == {setting: expected}
    for cmd, expected, query in (
        ("power off", "set_power_status", "sleep"),
        ("power on", "set_power_status", "on"),
        ("mode acoustic", "set_quiet_status", "acoustic"),
        ("volume 0", "set_volume_main", "_v=0"),
        ("volume up", "volume_up_main", ""),
        ("volume down", "volume_down_main", ""),
        ("test-chord", None, ""),
    ):
        out, _ = await cli("--yes", *cmd.split())
        assert out == "OK\n"
        assert fake_piano.last.command == expected
        assert fake_piano.last.query_string.rstrip("=") == query
    assert fake_piano.last.path == "/ctrl/putNoteOn.php"
    out, _ = await cli("--quiet", "--yes", "repeat", "album-all")
    assert not out
    assert fake_piano.requests[-2].query == {"repeat": "album_all"}
    fake_piano.master_body = "{}"
    assert "-" in (await cli("repeat"))[0]


async def test_browse_and_refresh(cli, fake_piano):
    """Library names translate to the correct firmware groups and IDs."""
    fake_piano.command_body_for.update(
        get_song_list=ok_envelope(song_list=[{"song_id": "7", "song_title": "First"}]),
        get_album_list=ok_envelope(
            album_list=[{"album_id": "4", "album_title": "Second"}]
        ),
        get_song_list_in_album=ok_envelope(
            song_list=[{"song_id": "2", "song_title": "Third"}]
        ),
        get_playlist_list=ok_envelope(
            playlist_list=[{"playlist_id": "3", "playlist_title": "Clair"}]
        ),
        get_item_list_in_playlist=ok_envelope(
            item_list=[{"item_id": "9", "song_title": "Fourth"}]
        ),
    )
    for cmd, group, title in (
        ("songs shared", "pc_sharing_folder", "First"),
        ("albums recordings", "my_recordings", "Second"),
        ("songs built-in --album 4", "built_in_songs", "Third"),
        ("playlists demo", "demo_playlist", "Clair"),
        ("items user 3", "playlists", "Fourth"),
    ):
        out, _ = await cli(*cmd.split())
        assert title in out
        assert fake_piano.last.query["group"] == group
    out, _ = await cli("search", "Clair")
    rows = [line.split(maxsplit=3) for line in out.splitlines()]
    assert ["song", "downloaded", "24", "Clair de lune"] in rows
    assert ["playlist", "user", "3", "Clair"] in rows
    assert not any(
        req.command == "get_radio_channel_list" for req in fake_piano.requests
    )
    out, _ = await cli("--yes", "--json", "search", "Chopin", "--radio", "--limit", "1")
    assert json.loads(out)[0]["id"] == 31
    out, _ = await cli("library", "lookup", "d", "1")
    assert "Angel" in out
    await cli("library", "lookup", "q", "224", code=1)
    out, _ = await cli("library", "dump")
    assert "Clair de lune" in out
    assert "50 Greats" in out

    def change_stamp() -> None:
        fake_piano.master_body = dumps({"apictrl": {"update_window": "1234"}})

    fake_piano.on_master = change_stamp
    await cli("--yes", "library", "refresh")
    assert any(req.path == "/ctrl/setRefreshDB.php" for req in fake_piano.requests)
    assert fake_piano.requests[-2].path == "/ctrl/master.json"


async def test_play_and_cue(cli, fake_piano):
    """Exercise every selector including the split between cue and single play."""
    for command, endpoint, query in (
        ("play", "play", {}),
        (
            "play song shared 7 --single",
            "play_single_song",
            {"group": "pc_sharing_folder", "id": "7"},
        ),
        ("cue song built-in 4", "load_song", {"group": "built_in_songs", "id": "4"}),
        ("play title Clair", "play_song", {"search_title": "Clair"}),
        ("cue title Clair", "load_song", {"search_title": "Clair"}),
        (
            "play genre rnb-soul --select random",
            "play_song",
            {"group": "built_in_songs", "folder": "rnb_soul", "select": "random"},
        ),
        ("cue album my-songs 0", "load_album", {"group": "my_songs", "album_id": "0"}),
        (
            "play playlist user 3",
            "play_playlist",
            {"group": "playlists", "playlist_id": "3"},
        ),
        (
            "cue item demo 6",
            "load_playlist_item",
            {"group": "demo_playlist", "item_id": "6"},
        ),
        ("pause", "pause", {}),
        ("toggle", "play_pause", {}),
        ("stop", "stop", {}),
        ("next", "next_song", {}),
        ("prev", "prev_song", {}),
        ("restart", "back_song", {}),
    ):
        await cli("--yes", *command.split())
        assert fake_piano.requests[-2].command == endpoint
        assert fake_piano.requests[-2].query == query
    for value, expected in (("1:30.02", "90020"), ("2.5", "2500"), ("0", "0")):
        await cli("--yes", "seek", value)
        assert fake_piano.requests[-2].query == {"time": expected}


async def test_radio(cli, fake_piano):
    """Transport cannot quietly succeed in radio mode."""
    out, _ = await cli("--yes", "radio", "list")
    assert "Chopin" in out
    await cli("--yes", "radio", "play", "31")
    assert fake_piano.last_command("play_radio").query == {"channel_id": "31"}
    _, err = await cli("--yes", "play", code=1)
    assert "radio stop" in err
    await cli("--yes", "radio", "stop")
    assert fake_piano.last_command("stop_radio")


async def test_guard(cli, fake_piano, monkeypatch):
    """Wait for a short load. Do not write during stalls or while waking."""
    fake_piano.current_body = dumps({**CURRENT_INFO_PAYLOAD, "playback_status": "load"})
    fake_piano.on_current_info = fake_piano.stop_radio
    await cli("--yes", "play")
    assert [r.command for r in fake_piano.requests] == [
        "current_info",
        "current_info",
        "play",
        "current_info",
    ]
    fake_piano.on_current_info = None
    fake_piano.requests.clear()
    for change in (
        {"playback_status": "load"},
        {"song_length": "0"},
        {"power_status": "wakeup"},
    ):
        fake_piano.current_body = dumps({**CURRENT_INFO_PAYLOAD, **change})
        await cli("--yes", "play", code=1)
    assert all(r.command == "current_info" for r in fake_piano.requests)
    fake_piano.stop_radio()
    monkeypatch.setattr(_cli_guard, "_lock", Mock(side_effect=BlockingIOError))
    _, err = await cli("--yes", "stop", code=1)
    assert "in progress" in err


async def test_post_command_stall(cli, fake_piano):
    """The final check catches a load that never finishes."""

    def stall(command) -> None:
        fake_piano.current_body = dumps(
            {**CURRENT_INFO_PAYLOAD, "playback_status": "load"}
        )

    fake_piano.on_command = stall
    _, err = await cli("--yes", "cue", "song", "shared", "1", code=1)
    assert "stuck" in err
    assert [r.command for r in fake_piano.requests if r.command != "current_info"] == [
        "load_song"
    ]


async def test_notify(cli, fake_piano):
    """Temporary volume and previous playback are restored by default."""
    await cli("--yes", "notify", "song", "built-in", "12", "--volume", "10")
    assert fake_piano.last_command("play_single_song").query["id"] == "12"
    assert fake_piano.last_command("set_volume_main").query == {"_v": "100"}
    assert fake_piano.last_command("load_song").query["id"] == "24"
    fake_piano.requests.clear()
    await cli("--yes", "notify", "title", "Bell", "--no-restore", "--wait-timeout", "1")
    assert fake_piano.last_command("play_single_song").query == {"search_title": "Bell"}
    assert not any(r.command == "load_song" for r in fake_piano.requests)


async def test_notify_restore_stall(cli, fake_piano, monkeypatch):
    """A caught cleanup error still fails the CLI and prevents later writes."""

    def stall(command) -> None:
        if command == "play_single_song":
            fake_piano.current_body = dumps(
                {**CURRENT_INFO_PAYLOAD, "playback_status": "load"}
            )

    fake_piano.on_command = stall
    _, err = await cli(
        "--yes",
        "notify",
        "title",
        "Bell",
        "--volume",
        "10",
        "--wait-timeout",
        "0.01",
        code=1,
    )
    assert "stuck" in err
    assert [
        r.command
        for r in fake_piano.requests
        if r.command not in ("current_info", None)
    ] == ["set_volume_main", "play_single_song"]


async def test_intervening_stop(cli, fake_piano, tmp_path):
    """Another CLI command takes precedence over a delayed restore."""

    def change_stamp(command) -> None:
        if command == "play_single_song":
            fake_piano.on_current_info = mark_stop

    def mark_stop() -> None:
        clock = next((tmp_path / "cache" / "aiodisklavier").iterdir())
        os.utime(clock, (1, 1))

    fake_piano.on_command = change_stamp
    _, err = await cli("--yes", "notify", "title", "Bell", code=1)
    assert "intervened" in err
    assert not any(r.command == "load_song" for r in fake_piano.requests)


async def test_interrupt(cli, monkeypatch, fake_piano):
    """Keyboard interrupt exits 130 after the notification cleanup."""

    async def interrupt(self, timeout) -> Never:
        raise KeyboardInterrupt

    monkeypatch.setattr(
        client_module.Disklavier, "_async_wait_until_finished", interrupt
    )
    await cli("--yes", "notify", "title", "Bell", code=130)
    assert fake_piano.last_command("load_song")


def test_windows_lock(monkeypatch):
    """Check the byte range sent to the Windows lock API."""
    monkeypatch.setattr(sys, "platform", "win32")
    locking = Mock()
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_NBLCK=2)
    )
    _cli_guard._lock(123)
    locking.assert_called_once_with(123, 2, 1)


async def test_pacing(server, tmp_path, monkeypatch, fake_piano):
    """Successive independent clients respect the previous process's stamp."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    timings = []
    fake_piano.on_command = lambda name: timings.append(time.monotonic())
    for name in ("play", "stop"):
        async with _cli.aiohttp.ClientSession() as session:
            piano = _cli_guard.GuardedPiano(server.host, session, port=server.port)
            await getattr(piano, f"async_{name}")()
    assert timings[1] - timings[0] >= 1


async def test_smb_transfer(cli, smb_server, tmp_path):
    """Copy, inspect, rename and remove files on the in-memory share."""
    source = tmp_path / "file.mid"
    source.write_bytes(b"music")
    out, _ = await cli("share", "list")
    assert "PC Sharing Folder" in out
    await cli("--yes", "share", "mkdir", "Album")
    await cli("--yes", "share", "put", source, "Album/A.mid")
    assert smb_server.nodes["Album/A.mid"].data == b"music"
    out, _ = await cli("share", "ls", "-r")
    assert "Album/A.mid" in out
    out, _ = await cli("--json", "share", "stat", "Album/A.mid")
    assert json.loads(out)["size"] == 5
    await cli("--yes", "share", "mv", "Album/A.mid", "B.mid")
    assert (await cli("share", "exists", "B.mid"))[0] == "yes\n"
    await cli("share", "exists", "missing", code=1)
    dest = tmp_path / "new.mid"
    await cli("share", "get", "B.mid", dest)
    assert dest.read_bytes() == b"music"
    await cli("share", "get", "B.mid", dest, code=1)
    await cli("--yes", "share", "rm", "B.mid")
    await cli("--yes", "share", "rmdir", "Album")
    assert not smb_server.paths
    assert not (await cli("share", "ls"))[0]
    smb_server.add_file("Tree/A.mid", b"data")
    await cli("--yes", "share", "rm", "-r", "Tree")
    assert not smb_server.paths
    assert smb_server.connects == smb_server.closes


async def test_smb_password(cli, monkeypatch):
    """Passwords are requested privately and stay out of output."""
    await cli("share", "--ask-password", "list", code=1)
    terminal(monkeypatch, "")
    monkeypatch.setattr(_cli_share.getpass, "getpass", lambda prompt: "secret")
    out, err = await cli(
        "--verbose",
        "share",
        "--username",
        "me",
        "--ask-password",
        "--smb-port",
        "139",
        "list",
    )
    assert "secret" not in out + err


async def test_sync(cli, smb_server, tmp_path):
    """Preview is read-only. Prune and non-musical files require explicit flags."""
    local = tmp_path / "music"
    local.mkdir()
    for name in ("a.mid", "a.wav", "b.txt"):
        (local / name).write_bytes(b"local")
    smb_server.add_file("Album/old.mid", b"old")
    sync = ["share", "sync", local, "Album"]
    out, _ = await cli(*sync, "--prune")
    assert "Preview" in out
    assert "Album/a.wav" in out
    assert "Album/old.mid" in out
    assert "b.txt" not in out
    assert smb_server.paths == {"Album", "Album/old.mid"}
    out, err = await cli("--yes", "--json", *sync, "--apply", "--prune")
    assert json.loads(out)["removed"] == ["Album/old.mid"]
    assert "upload" in err
    assert smb_server.paths == {"Album", "Album/a.mid", "Album/a.wav"}
    out, _ = await cli("--json", *sync, "--suffix", "txt")
    assert json.loads(out)["uploaded"] == ["Album/b.txt"]
    await cli("--yes", "--quiet", *sync, "--all-files", "--apply", "--exclude", "b*")
    assert "Album/b.txt" not in smb_server.paths
    smb_server.fail_on["store", "Album/b.txt"] = OSError("failed")
    out, _ = await cli(
        "--yes",
        "--json",
        *sync,
        "--all-files",
        "--apply",
        "--continue-on-error",
        code=1,
    )
    assert json.loads(out)["failed"][0]["path"] == "Album/b.txt"


async def test_radio_timeout(cli, fake_piano, monkeypatch):
    """Treat the client's best-effort wait as a failure if radio never stops."""
    fake_piano.start_radio()
    fake_piano.radio_obeys = False
    monkeypatch.setattr(client_module, "RADIO_EXIT_TIMEOUT", 0)
    _, err = await cli("--yes", "radio", "stop", code=1)
    assert "did not confirm" in err
    await cli("--yes", "notify", "title", "Bell", code=1)
    assert not any(req.command == "play_single_song" for req in fake_piano.requests)


async def test_notify_rejected(cli, fake_piano):
    """A rejected song still permits restoration of the previous volume."""
    fake_piano.command_status_for["play_single_song"] = 400
    await cli("--yes", "notify", "title", "Missing", "--volume", "10", code=1)
    assert fake_piano.last_command("set_volume_main").query == {"_v": "100"}


async def test_share_protects_unrelated_files(cli, smb_server, tmp_path):
    """Refuse wildcard deletion and leave neighbouring local files alone."""
    smb_server.add_file("music.mid", b"song")
    await cli("--yes", "share", "rm", "*.mid", code=1)
    assert not smb_server.connects
    partial_file = tmp_path / "copy.part"
    partial_file.write_bytes(b"keep")
    await cli("share", "get", "music.mid", tmp_path / "copy")
    assert partial_file.read_bytes() == b"keep"


async def test_bad_state_keeps_secrets_out_of_errors(cli, fake_piano, monkeypatch):
    """A malformed state must not put account details on stderr."""
    monkeypatch.setattr(client_module, "JSON_RETRY_DELAY", 0)
    for payload in ('{"login":{"username":"SECRET"', '["SECRET"]'):
        fake_piano.master_body = payload
        out, err = await cli("--json", "status", "--extended", code=1)
        assert not out
        assert "master.json" in err
        assert "SECRET" not in err


async def test_stop_during_temporary_volume(cli, fake_piano, tmp_path):
    """Stop wins over playback restore, and a newer volume choice wins too."""

    def interrupt(command: str) -> None:
        if command == "play_single_song":
            fake_piano.on_current_info = stopped

    def stopped() -> None:
        clock = next((tmp_path / "cache" / "aiodisklavier").iterdir())
        os.utime(clock, (1, 1))
        fake_piano.current_body = dumps(
            {
                **CURRENT_INFO_PAYLOAD,
                "playback_position": "0",
                "volume_main": _current_volume,
            }
        )
        fake_piano.on_current_info = None

    fake_piano.on_command = interrupt
    for _current_volume, expected in (("25", "100"), ("10", "25")):
        fake_piano.stop_radio()
        fake_piano.requests.clear()
        _, err = await cli("--yes", "notify", "title", "Bell", "--volume", "25", code=1)
        assert "intervened" in err
        assert fake_piano.last_command("set_volume_main").query == {"_v": expected}
        assert not any(req.command == "load_song" for req in fake_piano.requests)


async def test_missing_duration_is_not_zero(cli, fake_piano):
    """Firmware omitting song length must still allow stop."""
    payload = CURRENT_INFO_PAYLOAD.copy()
    del payload["song_length"]
    fake_piano.current_body = dumps(payload)
    await cli("--yes", "stop")
    assert fake_piano.last_command("stop")


async def test_literal_share_targets(cli, smb_server):
    """Single-path operations cannot act on a wildcard or the share root."""
    for command in (
        ["rm", ""],
        ["rmdir", "/."],
        ["mv", "old", "/"],
        ["mv", "a*", "b"],
        ["put", "a", "b?"],
        ["mkdir", "*"],
    ):
        await cli("--yes", "share", *command, code=1)
    assert not smb_server.connects
