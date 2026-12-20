"""Protect the sequencer across shell invocations and during notification restores."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import time
from pathlib import Path
from typing import Any

from .client import Disklavier
from .const import (
    LOAD_SETTLE,
    MAX_RESPONSE_BYTES,
    PATH_API_BASE,
    PATH_CTRL_MASTER_JSON,
    PATH_CTRL_SEQ,
    PATH_CTRL_SONG_DB,
    PATH_CURRENT_INFO,
    PlaybackStatus,
    PowerStatus,
)
from .exceptions import DisklavierCommandError, DisklavierError
from .models import CurrentInfo

# Only these reads occur inside a guarded operation. In particular, fetching
# radio channels counts as a command even when restore does it implicitly.
_READS = {
    PATH_CURRENT_INFO,
    PATH_CTRL_MASTER_JSON,
    PATH_CTRL_SONG_DB,
    f"{PATH_API_BASE}/get_playlist_list",
}
_LOAD_POLLS = 20
_POLL_INTERVAL = 0.5
_SET_VOLUME = f"{PATH_API_BASE}/set_volume_main"
_RADIO_COMMANDS = {
    f"{PATH_API_BASE}/play_radio",
    f"{PATH_API_BASE}/stop_radio",
    f"{PATH_API_BASE}/get_radio_channel_list",
    _SET_VOLUME,
    PATH_CTRL_SEQ,
}


def _lock(fd: int) -> None:
    # Each CLI invocation has its own process. Closing the descriptor releases
    # the lock even after a crash. Never unlink the file while others can open it.
    if sys.platform != "win32":
        os.lockf(fd, os.F_TLOCK, 0)
    else:
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


class GuardedPiano(Disklavier):
    """Pace individual sequencer requests, including those inside async_notify."""

    _last_write: int | None = None
    _failure: DisklavierError | None = None
    _expect_radio: bool | None = None
    _intervened = False
    notification_volume: int | None = None

    def _clock(self) -> Path:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        directory = cache / "aiodisklavier"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        address = f"{self.host.casefold()}:{self._port}"
        return directory / hashlib.sha256(address.encode()).hexdigest()

    async def ready(self) -> CurrentInfo:
        """Wait for a healthy sequencer before changing the piano or its files."""
        for _ in range(_LOAD_POLLS):
            info = await self.async_get_current_info()
            if info.playback_status != PlaybackStatus.LOAD:
                break
            await asyncio.sleep(_POLL_INTERVAL)
        else:
            raise DisklavierError(
                "The sequencer is stuck loading. No further commands sent."
            )
        if info.power_status != PowerStatus.ON or info.playback_status is None:
            raise DisklavierError("The piano is asleep, waking or in an unknown state.")
        if not info.is_radio and info.song_title and info.duration_ms == 0:
            raise DisklavierError(
                "The loaded song has no duration. The sequencer may be stuck."
            )
        return info

    async def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> bytes:
        if path in _READS:
            return await super()._get(path, params, max_bytes=max_bytes)
        if self._failure and not (self._intervened and path == _SET_VOLUME):
            raise self._failure
        try:
            return await self._send(path, params, max_bytes)
        except DisklavierCommandError:
            # A rejected song selection still permits volume restoration.
            raise
        except (DisklavierError, OSError) as exc:
            # Notification cleanup normally tolerates failed restore steps.
            # Do not let it issue another command after a failed safety check.
            self._failure = DisklavierError(str(exc))
            raise

    async def _send(
        self, path: str, params: dict[str, Any] | None, max_bytes: int
    ) -> bytes:
        clock = self._clock()
        with clock.open("a+b") as handle:
            try:
                _lock(handle.fileno())
            except BlockingIOError as exc:
                raise DisklavierError(
                    "Another command is in progress. Retry when it finishes."
                ) from exc
            stamp = clock.stat()
            if self._last_write is not None and stamp.st_mtime_ns != self._last_write:
                self._intervened = True
                self._failure = DisklavierError(
                    "Another command intervened. Cancelling playback restore."
                )
                if path != _SET_VOLUME:
                    raise self._failure
            # Keep the lock across the check and send, never while waiting for
            # a notification to finish. A second CLI can still stop the music.
            elapsed = max(0.0, time.time() - stamp.st_mtime)
            await asyncio.sleep(max(0.0, LOAD_SETTLE - elapsed))
            info = await self.ready()
            # A second shell may have stopped a notification. Only undo our
            # temporary volume if this cannot raise the volume of new music
            # or overwrite a level chosen since the interruption.
            if self._intervened and (
                not info.is_stopped or info.volume != self.notification_volume
            ):
                raise DisklavierError("Another command intervened. Check the volume.")
            if info.is_radio and path not in _RADIO_COMMANDS:
                raise DisklavierError("Radio is active. Use 'radio stop' first.")
            try:
                response = await super()._get(path, params, max_bytes=max_bytes)
                if path == f"{PATH_API_BASE}/play_radio":
                    self._expect_radio = True
                elif path == f"{PATH_API_BASE}/stop_radio":
                    self._expect_radio = False
                return response
            finally:
                clock.touch()
                self._last_write = clock.stat().st_mtime_ns

    async def finish(self) -> CurrentInfo:
        """Surface a swallowed failure and let the last selection settle."""
        if self._failure:
            raise self._failure
        await asyncio.sleep(LOAD_SETTLE)
        info = await self.ready()
        if self._expect_radio is not None and info.is_radio != self._expect_radio:
            raise DisklavierError("The piano did not confirm the requested radio mode.")
        return info
