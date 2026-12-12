"""Tests for the Disklavier client, against a fake piano served over real HTTP."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from aiodisklavier import (
    Disklavier,
    DisklavierCommandError,
    DisklavierConnectionError,
    DisklavierEnvelopeError,
    DisklavierResponseError,
    PlaylistGroup,
    PowerStatus,
    QuietMode,
    RepeatMode,
    SongGroup,
)
from aiodisklavier import client as client_module
from aiodisklavier.const import JSON_RETRY_ATTEMPTS, MAX_RESPONSE_BYTES, PATH_API_BASE

from .conftest import CURRENT_INFO_PAYLOAD, FakePiano, dumps, radio_channel_list

# ----------------------------------------------------------------------
# State
# ----------------------------------------------------------------------


async def test_get_static_info(piano: Disklavier) -> None:
    """Static info is fetched and parsed."""
    info = await piano.async_get_static_info()
    assert info.disklavier_id == "DKV000000000000"
    assert info.model == "PRO"


async def test_get_current_info(piano: Disklavier) -> None:
    """Current info is fetched and parsed."""
    info = await piano.async_get_current_info()
    assert info.volume == 100
    assert info.position_ms == 516000


async def test_get_master_state_uses_internal_endpoint(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Extended state comes from the internal master.json."""
    master = await piano.async_get_master_state()
    assert master.repeat is RepeatMode.OFF
    assert fake_piano.last.path == "/ctrl/master.json"


# ----------------------------------------------------------------------
# Error handling
# ----------------------------------------------------------------------


async def test_http_400_raises_command_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """The firmware signals every bad argument as a plain 400."""
    fake_piano.command_status = 400
    fake_piano.command_body = "400 Bad Request"
    with pytest.raises(DisklavierCommandError):
        await piano.async_play()


@pytest.mark.parametrize(
    "call",
    [
        lambda p: p.async_get_songs(SongGroup.MY_RECORDINGS),
        lambda p: p.async_get_albums(SongGroup.MY_RECORDINGS),
        lambda p: p.async_get_songs_in_album(1, SongGroup.MY_RECORDINGS),
        lambda p: p.async_get_playlists(PlaylistGroup.PLAYLISTS),
        lambda p: p.async_get_playlist_items(1, PlaylistGroup.PLAYLISTS),
    ],
    ids=["songs", "albums", "songs_in_album", "playlists", "playlist_items"],
)
async def test_empty_library_returns_empty_list(
    piano: Disklavier,
    fake_piano: FakePiano,
    call: Callable[[Disklavier], Awaitable[list[object]]],
) -> None:
    """An empty library is an error envelope inside HTTP 200, translated back to [].

    The envelope -- seen on real hardware for an empty My Recordings -- still carries
    ``song_list: []``, so the error spelling is the firmware's, not a fault. Every
    browse method must apply the same translation.
    """
    fake_piano.command_body = dumps(
        {"status": "error", "error_info": "no song", "song_list": []}
    )
    assert await call(piano) == []


async def test_no_playlist_means_an_empty_list_only_when_listing_playlists(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """An ENSPIRE PRO on 5.25.01 answered this way with no user playlists.

    When asking for the contents of a particular playlist, the same answer could
    mean the playlist does not exist.
    """
    fake_piano.command_body = dumps(
        {"status": "error", "error_info": "no playlist", "playlist_list": []}
    )
    assert await piano.async_get_playlists(PlaylistGroup.PLAYLISTS) == []

    with pytest.raises(DisklavierEnvelopeError) as excinfo:
        await piano.async_get_playlist_items(1, PlaylistGroup.PLAYLISTS)
    assert excinfo.value.error_info == "no playlist"


async def test_null_list_in_empty_envelope_is_tolerated(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """A null where the envelope's list should be is treated as empty, not iterated.

    The confirmed firmware envelope always carries ``[]``, but a broken or spoofed
    device could send ``null``; that must not escape as a bare ``TypeError``.
    """
    fake_piano.command_body = dumps(
        {"status": "error", "error_info": "no song", "song_list": None}
    )
    assert await piano.async_get_songs(SongGroup.MY_RECORDINGS) == []
    fake_piano.command_body = dumps(
        {"status": "error", "error_info": "no song", "album_list": None}
    )
    assert await piano.async_get_albums(SongGroup.MY_RECORDINGS) == []
    fake_piano.command_body = dumps(
        {"status": "error", "error_info": "no song", "playlist_list": None}
    )
    assert await piano.async_get_playlists(PlaylistGroup.PLAYLISTS) == []


async def test_error_envelope_raises_structured_response_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """A non-library error envelope raises, carrying the envelope's fields.

    The shape the firmware uses when a command cannot be served -- for example when
    the DisklavierRadio service is unavailable -- is an error envelope inside HTTP
    200. The exception's attributes let callers tell such envelopes apart without
    parsing the message string.
    """
    fake_piano.command_body_for = {
        "get_radio_channel_list": dumps(
            {"status": "error", "error_info": "not available"}
        )
    }
    with pytest.raises(DisklavierEnvelopeError, match="not available") as excinfo:
        await piano.async_get_radio_channels()
    assert excinfo.value.command == "get_radio_channel_list"
    assert excinfo.value.error_info == "not available"
    # It is the piano's answer rather than a fault in the HTTP exchange.
    assert excinfo.value.http_status is None


async def test_envelope_error_is_still_a_response_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Code written before the envelope got its own class keeps catching it.

    ``DisklavierEnvelopeError`` narrows ``DisklavierResponseError`` rather than replacing
    it, and the fields earlier releases exposed on the parent are still read from there.
    """
    fake_piano.command_body_for = {
        "get_radio_channel_list": dumps({"status": "error", "error_info": "nope"})
    }
    with pytest.raises(DisklavierResponseError) as excinfo:
        await piano.async_get_radio_channels()
    assert excinfo.value.error_info == "nope"


async def test_a_malformed_reply_is_not_an_envelope_error(
    piano: Disklavier, fake_piano: FakePiano, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Garbage on the wire must not be catchable as the piano declining.

    This is the distinction the subclass exists for: a caller that treats "the radio
    service said no" as routine would otherwise swallow a truncated reply along with it.
    """
    monkeypatch.setattr(client_module, "JSON_RETRY_DELAY", 0.0)
    fake_piano.command_body_for = {"get_radio_channel_list": '{"status": "ok", "chan'}
    with pytest.raises(DisklavierResponseError) as excinfo:
        await piano.async_get_radio_channels()
    assert not isinstance(excinfo.value, DisklavierEnvelopeError)


async def test_invalid_json_raises_response_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """A persistently non-JSON body is reported clearly rather than crashing."""
    fake_piano.current_body = "<html>nope</html>"
    with pytest.raises(DisklavierResponseError):
        await piano.async_get_current_info()


async def test_truncated_json_is_retried(
    piano: Disklavier, fake_piano: FakePiano, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A part-written state file must be re-read, not surfaced as a fault.

    The daemon rewrites these files in place, so a poll can catch one mid-write. Seen on
    real hardware: /api/current_info came back cut off at 203 bytes.
    """
    monkeypatch.setattr(client_module, "JSON_RETRY_DELAY", 0.0)

    truncated = dumps(CURRENT_INFO_PAYLOAD)[:203]
    fake_piano.current_body = truncated

    def _heal() -> None:
        fake_piano.current_body = dumps(CURRENT_INFO_PAYLOAD)

    fake_piano.on_current_info = _heal

    info = await piano.async_get_current_info()
    assert info.volume == 100
    # One truncated read, then a good one.
    assert len(fake_piano.requests) == 2


async def test_truncated_multibyte_read_is_retried(
    piano: Disklavier, fake_piano: FakePiano, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read cut inside a multibyte character retries like any other truncation.

    The libraries carry non-ASCII titles, so a mid-write read will eventually land
    inside one. The resulting ``UnicodeDecodeError`` must feed the retry loop, not
    escape raw to the caller.
    """
    monkeypatch.setattr(client_module, "JSON_RETRY_DELAY", 0.0)

    payload = dict(CURRENT_INFO_PAYLOAD, song_title="月の光")
    whole = json.dumps(payload, ensure_ascii=False).encode()
    # One byte into the three-byte character: undecodable, not merely unparsable.
    fake_piano.current_raw = whole[: whole.index("月".encode()) + 1]

    def _heal() -> None:
        fake_piano.current_raw = whole

    fake_piano.on_current_info = _heal

    info = await piano.async_get_current_info()
    assert info.song_title == "月の光"
    # One undecodable read, then a good one.
    assert len(fake_piano.requests) == 2


async def test_persistent_multibyte_truncation_raises_response_error(
    piano: Disklavier, fake_piano: FakePiano, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decode failure that never heals exhausts the retries into the library's error."""
    monkeypatch.setattr(client_module, "JSON_RETRY_DELAY", 0.0)

    whole = json.dumps(
        dict(CURRENT_INFO_PAYLOAD, song_title="月の光"), ensure_ascii=False
    ).encode()
    fake_piano.current_raw = whole[: whole.index("月".encode()) + 1]

    with pytest.raises(DisklavierResponseError, match="invalid JSON"):
        await piano.async_get_current_info()
    assert len(fake_piano.requests) == JSON_RETRY_ATTEMPTS


async def test_oversized_response_raises_response_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """A body past the size ceiling is refused rather than buffered without limit."""
    fake_piano.current_raw = b"x" * (MAX_RESPONSE_BYTES + 1)
    with pytest.raises(DisklavierResponseError, match="exceeded"):
        await piano.async_get_current_info()
    # Oversize is not truncation: it must fail once, not burn retries re-reading it.
    assert len(fake_piano.requests) == 1


async def test_redirect_is_refused(piano: Disklavier, fake_piano: FakePiano) -> None:
    """A redirect is refused rather than followed.

    No endpoint this client calls legitimately redirects, and following one would hand
    the request to whatever host a spoofed piano names in the Location header.
    """
    fake_piano.command_status = 302
    fake_piano.command_headers = {"Location": f"{PATH_API_BASE}/current_info"}
    with pytest.raises(DisklavierResponseError, match="redirected") as excinfo:
        await piano.async_play()
    assert excinfo.value.http_status == 302
    # The Location target must never have been fetched.
    assert len(fake_piano.requests) == 1


async def test_null_terminated_json_is_accepted(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    r"""A complete payload with the daemon's trailing ``\n\0`` must parse as-is.

    Seen on real hardware: /api/current_info arrives as ``{...}\n\x00``. The NUL is a
    stable terminator, not a truncated read, so it must be stripped -- not retried.
    """
    fake_piano.current_body = dumps(CURRENT_INFO_PAYLOAD) + "\n\x00"
    info = await piano.async_get_current_info()
    assert info.volume == 100
    # Parsed on the first read; no retry.
    assert len(fake_piano.requests) == 1


async def test_connection_failure_raises_connection_error(
    offline_piano: Disklavier,
) -> None:
    """Transport failures surface as a connection error."""
    with pytest.raises(DisklavierConnectionError):
        await offline_piano.async_get_current_info()


async def test_timeout_raises_connection_error(
    server: TestServer, session: aiohttp.ClientSession, fake_piano: FakePiano
) -> None:
    """A piano that accepts the connection but never answers is a connection error."""
    fake_piano.delay = 1.0
    assert server.port is not None
    slow = Disklavier(server.host, session, port=server.port, timeout=0.05)
    with pytest.raises(DisklavierConnectionError, match="Timeout"):
        await slow.async_get_current_info()


@pytest.mark.parametrize("status", [500, 503])
async def test_server_error_raises_connection_error(
    piano: Disklavier, fake_piano: FakePiano, status: int
) -> None:
    """A 5xx is a transport-level fault, mapped like any other client error.

    The web server answers 5xx when what sits behind it has fallen over: the HTTP layer
    misbehaving, not the piano answering. Transient, so it belongs with the faults a
    caller retries.
    """
    fake_piano.command_status = status
    fake_piano.command_body = "boom"
    with pytest.raises(DisklavierConnectionError, match=str(status)):
        await piano.async_play()


@pytest.mark.parametrize("status", [401, 403, 404, 405])
async def test_other_client_errors_are_answers_not_outages(
    piano: Disklavier, fake_piano: FakePiano, status: int
) -> None:
    """A 4xx other than 400 is the piano's answer, and must not look like an outage.

    These used to fall through ``raise_for_status`` into ``DisklavierConnectionError``,
    which is the error a poller treats as "unreachable, try again" -- so a firmware
    that simply does not serve an endpoint would have been retried for ever, and
    reported as offline, rather than recognised as unsupported.
    """
    fake_piano.command_status = status
    with pytest.raises(DisklavierResponseError) as excinfo:
        await piano.async_play()
    assert excinfo.value.http_status == status
    assert not isinstance(excinfo.value, DisklavierEnvelopeError)


async def test_a_missing_internal_endpoint_is_a_response_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """The case the mapping exists for: a piano without ``/ctrl/master.json``.

    The internal endpoints are unversioned, so they are where another model or firmware
    is most likely to differ. A 404 there says "not on this piano", once and for all.
    """
    fake_piano.ctrl_status = 404
    with pytest.raises(DisklavierResponseError) as excinfo:
        await piano.async_get_master_state()
    assert excinfo.value.http_status == 404


async def test_connection_drop_mid_body_raises_connection_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """A body cut off by the connection dropping is a connection error.

    Distinct from the daemon's mid-write truncation, which arrives complete at the
    HTTP level on a healthy connection and is retried: a transport that died is not
    retried, it is reported.
    """
    fake_piano.drop_mid_body = True
    with pytest.raises(DisklavierConnectionError):
        await piano.async_get_current_info()
    assert len(fake_piano.requests) == 1


async def test_non_object_json_raises_response_error(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Valid JSON that is not an object is still unusable."""
    fake_piano.current_body = dumps([1, 2, 3])
    with pytest.raises(DisklavierResponseError, match="unexpected JSON"):
        await piano.async_get_current_info()


async def test_host_property(piano: Disklavier, server: TestServer) -> None:
    """The client exposes the host it was built with."""
    assert piano.host == server.host


# ----------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("async_play", "play"),
        ("async_pause", "pause"),
        ("async_stop", "stop"),
        ("async_play_pause", "play_pause"),
        ("async_next_song", "next_song"),
        ("async_previous_song", "prev_song"),
        ("async_restart_song", "back_song"),
        ("async_volume_up", "volume_up_main"),
        ("async_volume_down", "volume_down_main"),
    ],
)
async def test_transport_commands(
    piano: Disklavier, fake_piano: FakePiano, method: str, expected: str
) -> None:
    """Each transport helper hits the right versioned command path."""
    await getattr(piano, method)()
    assert fake_piano.last.path.startswith(f"{PATH_API_BASE}/")
    assert fake_piano.last.command == expected


async def test_set_volume_sends_value(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Volume is sent as _v."""
    await piano.async_set_volume(42)
    assert fake_piano.last.command == "set_volume_main"
    assert fake_piano.last.query["_v"] == "42"


@pytest.mark.parametrize("volume", [-1, 101, 999])
async def test_set_volume_rejects_out_of_range(piano: Disklavier, volume: int) -> None:
    """Out-of-range volumes fail locally rather than as an opaque 400."""
    with pytest.raises(ValueError, match="volume must be between"):
        await piano.async_set_volume(volume)


async def test_power_uses_valueless_flag(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Power is a valueless flag, not a key=value pair.

    The firmware tests ``isset($_GET["sleep"])``, so the flag must be present with an empty
    value. Sending ``sleep=on`` would happen to work, but ``&sleep`` is what the app does.
    """
    await piano.async_turn_off()
    assert fake_piano.last.command == "set_power_status"
    assert "sleep" in fake_piano.last.query
    assert fake_piano.last.query["sleep"] == ""
    assert "sleep=" in fake_piano.last.query_string


async def test_turn_on_uses_on_flag(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Waking uses the 'on' flag."""
    await piano.async_turn_on()
    assert fake_piano.last.command == "set_power_status"
    assert "on" in fake_piano.last.query


async def test_wakeup_cannot_be_requested(piano: Disklavier) -> None:
    """WAKEUP is reported by the piano, never commanded."""
    with pytest.raises(ValueError, match="cannot be requested"):
        await piano.async_set_power(PowerStatus.WAKEUP)


async def test_quiet_mode_uses_valueless_flag(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Quiet mode is also a valueless flag."""
    await piano.async_set_quiet_mode(QuietMode.QUIET)
    assert fake_piano.last.command == "set_quiet_status"
    assert fake_piano.last.query["quiet"] == ""


async def test_headphone_mode_cannot_be_requested(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """HEADPHONE is reported while headphones are plugged in, never commanded.

    Confirmed on hardware: ``set_quiet_status?headphone`` answers HTTP 400. Refused here
    so the failure is local and says why.
    """
    with pytest.raises(ValueError, match="HEADPHONE"):
        await piano.async_set_quiet_mode(QuietMode.HEADPHONE)
    assert fake_piano.requests == []


async def test_seek_uses_internal_endpoint(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Seeking is only possible through setSeq.php."""
    await piano.async_seek(120000)
    assert fake_piano.last.path == "/ctrl/setSeq.php"
    assert fake_piano.last.query["time"] == "120000"


async def test_seek_rejects_negative(piano: Disklavier) -> None:
    """A negative seek is a programming error, caught locally."""
    with pytest.raises(ValueError, match="must not be negative"):
        await piano.async_seek(-1)


async def test_set_repeat_uses_internal_endpoint(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Repeat is only possible through setSong.php."""
    await piano.async_set_repeat(RepeatMode.MEDIA_SHUFFLE)
    assert fake_piano.last.path == "/ctrl/setSong.php"
    assert fake_piano.last.query["repeat"] == "media_shuffle"


# ----------------------------------------------------------------------
# Library browsing
# ----------------------------------------------------------------------


async def test_song_list_uses_song_list_key(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Song groups return song_list."""
    fake_piano.command_body = dumps(
        {
            "status": "ok",
            "error_info": "",
            "song_list": [{"song_id": 1, "song_title": "Angel"}],
        }
    )
    songs = await piano.async_get_songs(SongGroup.BUILT_IN_SONGS)
    assert songs == [songs[0]]
    assert songs[0].song_id == 1
    assert songs[0].title == "Angel"


async def test_song_list_accepts_item_list_key(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """Playlist-ish groups return item_list instead, keyed by item_id."""
    fake_piano.command_body = dumps(
        {
            "status": "ok",
            "error_info": "",
            "item_list": [{"item_id": 7, "song_title": "Down in History"}],
        }
    )
    songs = await piano.async_get_songs(SongGroup.BUILT_IN_PLAYLIST)
    assert songs[0].song_id == 7
    assert songs[0].title == "Down in History"


async def test_get_playlists(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Playlists are parsed."""
    fake_piano.command_body = dumps(
        {
            "status": "ok",
            "error_info": "",
            "playlist_list": [{"playlist_id": 1, "playlist_title": "RR Christmas"}],
        }
    )
    playlists = await piano.async_get_playlists(PlaylistGroup.PLAYLISTS)
    assert playlists[0].playlist_id == 1
    assert playlists[0].title == "RR Christmas"


async def test_get_radio_channels(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Radio channels are parsed."""
    fake_piano.command_body_for = {
        "get_radio_channel_list": radio_channel_list(
            [{"channel_id": 1, "channel_title": "Sampler"}]
        )
    }
    channels = await piano.async_get_radio_channels()
    assert channels[0].channel_id == 1
    assert channels[0].title == "Sampler"


async def test_radio_channels_are_read_once(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """The channel list is cached, because asking for it is not free.

    Found on hardware: ``get_radio_channel_list`` stops the sequencer. A song that was
    playing fell silent and one paused at 34 s came back rewound to zero, every time.
    So the list is read once and served from the client after that, and a caller can
    choose the moment the one interruption happens.
    """
    first = await piano.async_get_radio_channels()
    second = await piano.async_get_radio_channels()
    assert first == second
    asked = [r for r in fake_piano.requests if r.command == "get_radio_channel_list"]
    assert len(asked) == 1
    # A caller that mutates its copy does not reach the cache.
    first.clear()
    assert await piano.async_get_radio_channels() == second


async def test_reading_the_radio_channels_waits_out_the_reset_it_causes(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """A real read returns once the sequencer has finished reloading, not before.

    From hardware: for a second or so after the list arrives the piano reports ``load``
    and drops what it is sent. A restore that read the list and cued a song straight
    after had the cue ignored, and the piano was left on the wrong song.
    """
    statuses = iter(["load", "load", "pause"])

    def _advance() -> None:
        fake_piano.current_body = dumps(
            {**CURRENT_INFO_PAYLOAD, "playback_status": next(statuses, "pause")}
        )

    _advance()
    fake_piano.on_current_info = _advance

    await piano.async_get_radio_channels()
    commands = [request.command for request in fake_piano.requests]
    assert commands == ["get_radio_channel_list"] + ["current_info"] * 3

    # Served from the cache there is no reset, so nothing to wait for.
    await piano.async_get_radio_channels()
    assert len(fake_piano.requests) == 4


async def test_radio_channels_can_be_re_read(
    piano: Disklavier, fake_piano: FakePiano
) -> None:
    """``refresh=True`` re-reads: the line-up changes, and ids are positions in it."""
    assert [c.channel_id for c in await piano.async_get_radio_channels()] == [1, 31]
    fake_piano.command_body_for = {
        "get_radio_channel_list": radio_channel_list(
            [{"channel_id": 30, "channel_title": "Chopin"}]
        )
    }
    assert [c.channel_id for c in await piano.async_get_radio_channels()] == [1, 31]
    refreshed = await piano.async_get_radio_channels(refresh=True)
    assert [c.channel_id for c in refreshed] == [30]


async def test_play_song_load_only(piano: Disklavier, fake_piano: FakePiano) -> None:
    """load_only cues a song without starting it."""
    await piano.async_play_song(24, SongGroup.DOWNLOADED_SONGS, load_only=True)
    assert fake_piano.last.command == "load_song"
    assert fake_piano.last.query["id"] == "24"
    assert fake_piano.last.query["group"] == "downloaded_songs"


async def test_play_song_plays(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Without load_only the song starts."""
    await piano.async_play_song(24, SongGroup.DOWNLOADED_SONGS)
    assert fake_piano.last.command == "play_song"


async def test_play_search(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Fuzzy search is passed straight through."""
    await piano.async_play_search("Clair")
    assert fake_piano.last.command == "play_song"
    assert fake_piano.last.query["search_title"] == "Clair"


async def test_play_search_rejects_empty_title(piano: Disklavier) -> None:
    """An empty search would match unpredictably, so it is refused."""
    with pytest.raises(ValueError, match="must not be empty"):
        await piano.async_play_search("")


@pytest.mark.parametrize(
    ("load_only", "single", "expected"),
    [
        (False, False, "play_song"),
        (False, True, "play_single_song"),
        (True, False, "load_song"),
        # load_only wins: there is nothing to play, so 'single' is meaningless.
        (True, True, "load_song"),
    ],
)
async def test_song_command_selection(
    piano: Disklavier,
    fake_piano: FakePiano,
    load_only: bool,
    single: bool,
    expected: str,
) -> None:
    """Cue, play, and play-one-and-stop map to distinct firmware commands."""
    await piano.async_play_song(
        1, SongGroup.BUILT_IN_SONGS, load_only=load_only, single=single
    )
    assert fake_piano.last.command == expected


async def test_play_single_search(piano: Disklavier, fake_piano: FakePiano) -> None:
    """Search supports the one-shot variant too."""
    await piano.async_play_search("Clair", single=True)
    assert fake_piano.last.command == "play_single_song"


async def test_play_test_chord(piano: Disklavier, fake_piano: FakePiano) -> None:
    """The test chord goes to the MIDI daemon endpoint, not the sequencer."""
    await piano.async_play_test_chord()
    assert fake_piano.last.path == "/ctrl/putNoteOn.php"
