# Yamaha Disklavier ENSPIRE — local API

Reference for building a local-control integration, compiled entirely from what the piano
itself serves on your own network: an HTTP API for control and state (§1–§7), and an SMB
share for getting content onto the instrument (§8). Verified against a unit running
**5.24.00** (`PRO`, grand, region `World`). Observations from a second PRO grand are
labelled **5.02.00** or **5.25.01**, the versions it ran before and after an update.

Every claim is marked with where it came from:

- **[live]** — observed by calling the piano and reading what came back. The strongest
  evidence here: the device's actual behaviour, not a description of it.
- **[api-test]** — `/ctrl/api_test.html`, an API test page the piano serves. Yamaha's own
  harness, and effectively the API's documentation.
- **[app]** — the piano's web app, served at `/ctrl/main.php` with its JavaScript under
  `/js/`. What the piano's own UI does.
- **[inferred]** — deduced from observed behaviour, not directly confirmed.

Everything below is reproducible with `curl` and a browser against a stock piano. Where a fact
could not be established that way it is either omitted or listed in §9 as unknown, rather than
guessed at.

---

## 1. There are two APIs

**Use the first one.**

| | `/api/` — *open API* | `/ctrl/` — *internal* |
|---|---|---|
| Contract | Versioned (`api_version` 1.0, rev 1) | Unversioned |
| Shape | `/api/1.0/<command>?<params>`, JSON with a `status`/`error_info` envelope | One endpoint per subsystem, no envelope |
| Errors | Proper HTTP 400 | HTTP 200 regardless; errors echoed into the body |
| Coverage | Transport, volume, power, quiet, library, radio | Everything, including settings the app exposes |
| Intended for | External consumers | The piano's own web UI |

Build against `/api/` and drop to `/ctrl/` only for what `/api/` doesn't cover (§5).

Neither requires authentication on a piano with no passcode set. **[live]**

### Finding the open API

Worth stating plainly, because it is easy to miss: **almost nothing the piano serves points at
the open API.** The web UI drives `/ctrl/` directly — mirror all 41 of its JavaScript files and
you will extract 47 endpoints, none of them under `/api/`. The ENSPIRE Controller phone app is
only a launcher: it calls `getDescription.php`, `putNoteOn.php` and `setSystem.php`, then opens
the piano's web UI in a webview. **[app]**

One way in is **`/ctrl/api_test.html`**, an 81 KB test harness the piano serves at that
path. Nothing links to it, so you have to know the URL — but it is present on a stock piano, it
exercises the open API end to end, and it is where the versioned `/api/1.0/` form appears:
**[api-test]**

```js
url: '../api/1.0/' + elem + parm,
$.getJSON("../api/1.0/static_info", ...)
$.getJSON("../api/1.0/current_info", ...)
```

It also carries a table of 78 worked example calls covering nearly every command, which is
where much of §4 comes from. Open it in a browser against your own piano and it will drive the
API live.

Before opening the Controller itself, check `firmware.exist` in `/ctrl/master.json`.
When it is `yes`, the startup code in `frame.js` can send
`setIdcfunc.php?function=firmware_update` without a click. A cookie suppresses repeat
notices. **[app]** (5.02.00) On 5.02.00 the piano displayed an update
dialog. Cancelling it cleared the dialog and left the firmware unchanged. **[live]**

---

## 2. Discovery

**SSDP M-SEARCH** on `239.255.255.250:1900`: **[live]**

```
ST: urn:schemas-upnp-org:device:Disklavier:1
```

The piano answers with a `LOCATION` on port 49152. Fetching it — or
`GET /ctrl/getDescription.php` on port 80, which returns the same document — gives: **[live]**

```xml
<deviceType>urn:schemas-upnp-org:device:Disklavier:1</deviceType>
<friendlyName>DKV000000000000</friendlyName>
<manufacturer>YAMAHA CORPORATION</manufacturer>
<modelName>Disklavier ENSPIRE 5.24.00</modelName>
<presentationURL>http://192.168.1.50/ctrl/</presentationURL>
```

Prefer `/api/1.0/static_info` (§3) once you have an address — it is cleaner and gives a stable
id.

**Host facts [live]:** lighttpd/1.4.35, PHP/5.4.27. Open ports: **80** (app + API), **139** and
**445** (Samba — the PC Sharing Folder share), **49152** (UPnP description). `/` 302-redirects
to `/ctrl/main.php`. MAC OUI `24:76:25` (Yamaha).

SMB is a second route for getting content onto the piano: drop a `.mid` into the *PC Sharing
Folder* share, call `GET /ctrl/setRefreshDB.php` to reindex, then play it by title. **[live]**

> **Not MusicCast.** `/YamahaExtendedControl/v1/...` returns 404, as do the Mark IV's
> `db_access/*.php` and `YamahaRemoteControl/ctrl.php`. Libraries written for MusicCast do not
> apply to this device. **[live]**

---

## 3. Open API — state

### `GET /api/1.0/static_info` **[live]**

Device identity. Does not change while the piano runs, so fetch it once.

```json
{ "api_version":"1.0", "api_revision":"1", "disklavier_id":"DKV000000000000",
  "enspire_region":"World", "enspire_version":"5.24.00", "enspire_model":"PRO",
  "piano_type":"grand" }
```

`disklavier_id` is the natural unique id for an integration.

### `GET /api/1.0/keyboard_info` **[live]** (5.25.01)

`AllKeysVelocity` holds 88 numbers, all zero at rest. The other fields are
`KeyNumberAverage`, `KeyVelocityAverage`, `KeyNumberLast`, `KeyVelocityLast` and
`KeyOnTotal`. There is no timestamp or pedal field. The test chord (§5) left all 88
entries at zero even when sampled eight times a second. How often the file changes
during playing by hand remains open.

Treat it as a snapshot — a note can come and go between reads. **[inferred]**

### `GET /api/1.0/current_info` **[live]**

Everything a media player needs, in one poll.

```json
{ "power_status":"on", "quiet_status":"acoustic", "playback_status":"pause",
  "playback_position":"516000", "volume_main":"100",
  "song_title":"Beethoven - Symphony No. 7, Movement 1.",
  "song_artist":"Ludwig van Beethoven",
  "song_folder":"Liszt's Beethoven's Symphony No. 7",
  "song_length":"851900" }
```

Positions and lengths are **milliseconds, as strings**. Every scalar is a string, numbers
included.

The three status fields take more values than their names suggest: **[live]**

| Field | Values seen | |
|---|---|---|
| `power_status` | `on` · `sleep` · `wakeup` | `wakeup` is transitional, about 12 s (§7.2) |
| `quiet_status` | `acoustic` · `quiet` · `headphone` | `headphone` is reported for as long as headphones are plugged in (`sbc.headphone: connected` in `master.json`). It cannot be requested: `set_quiet_status?headphone` answers 400 |
| `playback_status` | `play` · `pause` · `load` · `radio` | `load` is transitional, a second or two while the sequencer loads a song. `radio` stands for the whole time a DisklavierRadio channel is active (§4) |

The sequencer behind `playback_status` has a larger vocabulary of its own — the web app's
JavaScript tests `seq.status` against `stop`, `ffs`, `frs`, `record`, `rec_wait`, `nosong`,
`sync_play` and more **[app]** — and whether the open API ever reports any of those has not
been observed (§9). Treat an unlisted value as unknown rather than mapping it onto a
neighbour.

---

## 4. Open API — commands

`GET /api/1.0/<command>?<params>`. An unknown command, an unknown `group`, or an out-of-range
argument all return **HTTP 400** with the body `400 Bad Request`. **[live]**

### Two spellings of the same API **[live]**

| Form | Example |
|---|---|
| Version-namespaced (**preferred**) | `/api/1.0/set_volume_main?_v=50` |
| CGI form | `/api/api.php?_com=set_volume_main&_v=50` |

Checked for parity directly: identical bodies, identical 400s for an unknown command, an
unknown `group` and an out-of-range `_v`, and identical valueless-flag handling. Prefer the
versioned path — it carries the version `static_info` reports in `api_version`, and it is what
the piano's own test page calls. `/api/static_info` and `/api/1.0/static_info` both work,
likewise `current_info`.

### Transport **[api-test]**

`play` · `pause` · `stop` · `play_pause` · `next_song` · `prev_song` · `back_song` (restart
current song) · `record` · `test_rec` · `smartkey_unpause`

All of these except the recording pair are confirmed **[live]**.

### Volume and power

| Command | Args | |
|---|---|---|
| `set_volume_main` | `_v=0..100`; out of range → 400 | **[live]** |
| `volume_up_main` / `volume_down_main` | no args; steps by **10** | **[live]** |
| `set_power_status` | `on` or `sleep` as a **valueless flag** | **[live]** |
| `set_quiet_status` | `acoustic` or `quiet`, same style | **[live]** |
| `dkvtv_offline_mode` | `enter` or `exit` | **[api-test]** |

> **The flag style is real.** `/api/1.0/set_power_status?sleep` — a bare flag, no value.
> `?sleep=` works too, since presence is all that is checked, but omitting the flag entirely
> returns 400. Confirmed both ways. **[live]**

### Library groups **[live]**

Wherever `group=` appears. The right-hand column is the one-letter prefix the same library
reports in `master.json`, which matters for restoring a selection (§6).

| `group` | Prefix | |
|---|---|---|
| `built_in_songs` (also accepted as `built_in_song`) | `d` | factory library, 500 songs here |
| `built_in_playlist` | `l` | |
| `my_songs` | `s` | established by joining the album list to the database, below |
| `my_recordings` | `r` | |
| `pc_sharing_folder` | `f` | the SMB share |
| `downloaded_songs` | `y` | |

Playlist-specific groups: `demo_playlist` and `playlists`. **[api-test]**

**How `s` was established.** My Songs held no songs on this unit, so `s` was never seen as
the prefix of a loaded song — but the library still has a root album, and that was enough.
`get_album_list&group=my_songs` reports exactly one album, id 4. `song.json` holds exactly
one album row under the prefix `s`, keyed `s4`, with `album_id` 4. Every other prefix in the
database is accounted for by another library (`d` `f` `r` `y`, and `l` for playlists). So `s`
is My Songs, by join rather than by observation of `seq.song_pfix` itself. **[live]**

### Choosing what to play **[api-test]**

| Command | Args |
|---|---|
| `load_song` `play_song` `play_single_song` | `id=&group=` · or `search_title=` · or `group=built_in_songs&folder=<genre>&select=top\|random` |
| `load_album` `play_album` | `album_id=&group=` or `search_title=` |
| `load_playlist` `play_playlist` | `playlist_id=&group=` or `search_title=` |
| `load_playlist_item` `play_playlist_item` `play_single_playlist_item` | `item_id=&group=` |

Three verbs, three behaviours, all confirmed **[live]**:

- **`load_*`** cues without starting. `playback_status` stays `pause`.
- **`play_*`** starts, and continues into the rest of the library afterwards.
- **`play_single_*`** plays one item and stops — the right primitive for a notification.

`search_title` fuzzy-matches on the piano, so partial titles work: `search_title=Clair`
resolves to "Clair de lune". The test page includes non-Latin examples (`search_title=ムーン`),
so it is not ASCII-only. **[live]** / **[api-test]**

**Genres** for `folder=`, with the song-id span each covers. Derived by listing the built-in
albums and reading the ids in each — the genre folders and the built-in albums are the same
thing: **[live]**

| Genre | Album | Song ids | | Genre | Album | Song ids |
|---|---|---|---|---|---|---|
| `pop` | Pop | 1–64 | | `country` | Country | 192–204 |
| `rock` | Rock | 65–74 | | `holidays` | Holidays | 205–231 |
| `jazz` | Jazz | 75–131 | | `soundtrack` | Soundtrack | 232–249 |
| `rnb_soul` | R&B / Soul | 132–141 | | `piano50` | 50 Greats for the Piano | 250–299 |
| `classical` | Classical | 142–191 | | `lesson` | Lesson | 300–489 |
| | | | | `smartkey` | SmartKey | 490–500 |

### Listing the libraries **[live]**

`get_song_list&group=` · `get_album_list&group=` · `get_song_list_in_album&group=&album_id=` ·
`get_playlist_list&group=` · `get_item_list&group=` · `get_item_list_in_playlist&group=&playlist_id=`

```json
{"status":"ok","error_info":"","song_list":[{"song_id":28,"song_title":"20220905_181027"}, …]}
{"status":"ok","error_info":"","playlist_list":[{"playlist_id":1,"playlist_title":"RR Christmas"}, …]}
```

Two traps, both confirmed:

- **The list key changes with the group.** `get_song_list&group=built_in_playlist` returns
  **`item_list`** keyed by `item_id`, where a song group returns `song_list` keyed by
  `song_id`. Accept either.
- **An empty library is an error, not an empty list** — HTTP 200 carrying
  `{"status":"error","error_info":"no song","song_list":[]}`. Always check `status`.

### Radio

`get_radio_channel_list` · `play_radio&channel_id=<int>` · `stop_radio`. **[api-test]** All
three are confirmed **[live]**, on the one channel this account could play — channel 1, the
complimentary sampler. Unlike every other command, which answers with an empty body, these
answer with an envelope, and a bare one: `{"status":"ok"}`, with no `error_info` key.

**Radio is a mode, and it takes the piano over.** Everything below is **[live]**.

- **`get_radio_channel_list` is not a read.** It takes about two seconds, returns
  `{"status":"ok","channel_list":[{"channel_id":1,"channel_title":"…"}, …]}` — 50 channels in
  September 2026, 51 a month earlier, so ids are positions in a line-up that moves — and **it
  stops the sequencer.** A song that was playing went to `load` and came back stopped at
  zero: the music stopped. A song paused at 34 s came back rewound to zero. Both every time.
  Only a radio channel already playing carried on undisturbed. For a second or so after the
  reply the piano is reloading its song and drops whatever it is sent. Read the list once, at
  a quiet moment, and keep it.
- **`play_radio` answers in 2–4 s and the music follows a few seconds later.** In between,
  `master.json`'s `msgbox` holds `{"type":"exclusive","msg":"Connecting... "}`, which the
  piano's own interface shows as a modal with no buttons. From request to the first title
  was 4–7 s.
- **A channel outside the subscription answers
  `{"status":"error","error_info":"no subscription"}`** inside HTTP 200 — **and ends whatever
  channel was already playing.**
- **`current_info` goes blank.** `playback_status` reads `radio`; `playback_position` and
  `song_length` read `0`; title, artist and folder are empty strings. The programme is only
  in `master.json`, in a `radio` block: `info` (`connected` / `disconnected`), `status` (`""`
  off, `play` on a channel, and `channel` while the web app sits on its channel list),
  `radio_channel` — the channel's *title*, not its id — and `radio_title`, the song it is on.
- **The `seq` block misleads during radio.** Its `status` reads `play`, its `time` advances
  and its `endtime` is the radio song's length — but `song_pfix` and `song_id` still name the
  library song that was loaded beforehand. Read naively that is "the old song, playing, 22 s
  in". It is not.
- **The transport is ignored.** `play`, `pause`, `stop` and `next_song` all answered 200 and
  did nothing; so did `load_song` and `play_single_song`. A notification sent over the radio
  is accepted and never sounds. `set_volume_main` still works, and so, oddly, does
  `setSeq.php?time=`, which seeks within the song the *channel* is playing.
- **Only `stop_radio` ends it**, and it answers before it has finished. The reply comes in
  0.3–0.4 s; the piano then spends about a second in `load`, putting back the song it had
  before, and **drops commands for that second**. A `play_single_song` sent straight after
  the reply never sounded; sent once `current_info` had left both `radio` and `load`, it
  played. With no radio on, `stop_radio` still answers `ok` and disturbs nothing.
- **A paused position does not survive a visit to the radio.** A song paused at 34 s came
  back stopped at zero.

The piano's own interface treats all this as an exclusive mode too: it asks "would you like
to quit DisklavierRadio?" and sends `stop_radio` before it opens anything else. It drives the
radio through `setIdcfunc.php` (`function=play_radio`, `stop_radio`, `radio_channel_list`,
`set_radio_status`) rather than the open API. **[app]**

---

## 5. Internal API — what `/api/` doesn't cover

`GET /ctrl/<endpoint>.php?<params>`. These are what the piano's own web UI calls, so the
parameter names below are what it actually sends. **[app]** They return HTTP 200 regardless of
whether they worked — an invalid value is simply ignored — so the status code tells you
nothing. **[live]**

### `setSeq.php` — transport, including seek

`status=` `play` `pause` `stop` `ffs` (fast forward) `frs` (fast rewind) `back_song` `record`
`rec_wait` `audio_rec_wait` `smf_audio_rec_wait` **[app]**

**`time=<ms>` is the only way to seek** — the open API cannot seek at all. Confirmed exact:
seeking to 516000 reads back 516000. **[live]**

Also `ab_repeat=` for A–B repeat. **[app]**

### `setSong.php` — selection and repeat mode

`prefix=` `song_id=` `control=next` **[app]**

`repeat=` takes `off` `one` `media_all` `media_shuffle` `album_all` `album_shuffle`
`playlist_all` `playlist_shuffle`. All eight were sent and read back from `master.json`.
**[live]** Repeat and shuffle are one combined setting here, with no open API equivalent.

> ⚠️ Using `setSong.php?prefix=&song_id=` to reselect a song **starts playback** — it does not
> merely cue. To reselect quietly, use the open API's `load_song`. **[live]**

### `setVol.php` — per-channel mixer

One channel per call: `main` `headphone` `tg` `audio` `voice` `omni_in` `omni_out`
`digital_out` `metronome` `rec_level`, plus `mute=on|off`. **[app]**

### Others the web app drives **[app]**

| Endpoint | Params it sends |
|---|---|
| `setPiano.php` | `quiet=` `voice=` `reverb_type=` `reverb_depth=` |
| `setPlayFunc.php` | `left_hand=` `right_hand=` (part muting for practice) |
| `setRcs.php` | `status=` `on` `sleep` `rlesson` `rlive` `to_maint_user` · and `reboot`, which restarts the piano: it answers 200, stops responding, and was back on the network 32 s later, twice **[live]**. The open API answers before the song database is ready, so give it another 20–30 s before loading anything |
| `setSystem.php` | `lang=` `autooff_time=` `hp_vol_ctrl_status=` |
| `setAudioIO.php` | `omni_in_type=` `omni_in_delay=` `omni_out_type=` `digital_out=` `piano_delay=` `sync_out_level=` |
| `setMidiIO.php` | `midi_in_port=` `midi_out_port=` `midi_out_type=` `piano_rcv_ch=` `kbd_out_ch=` |
| `setIdcfunc.php` | `function=` `play_radio` `stop_radio` `radio_channel_list` `all_purchased_list` `last_purchased_list` `add_downloadlist` `end_downloadlist` `save_notification` |
| `setOnDemand.php` | `status=on\|off` · `cmd=ondemandStop` |
| `setGeneralXML.php` | `element=` `set_metronome` `metronome_modal` `set_timerplay` `onoff_timerplay` `purchased_list_end_off` |
| `setSbc.php` | `led=` |
| `setFilefunc.php` | `function=move_to_keep` |
| `setReset.php` | `set_reset=` — ⚠️ a reset; do not fire speculatively |
| `setRemoteLesson.php` / `setRemotelive.php` | `cmd=exit` |
| `setPage.php` | `event=` (UI page tracking) |
| `setMsgbox.php` | `type=exclusive&label=&msg=&wait=yes` — the web app raising its own "please wait" modal, which it expects the piano to clear |
| `setRefreshDB.php` | none — reindexes the song database. Returns 200; indexing takes a few seconds **[live]** |

`setGeneralXML.php` takes an `element=` naming the thing to change plus that element's own
parameters, rather than a fixed signature, which suggests a generic passthrough rather than a
typed endpoint. **[inferred]**

The 5.02.00 web app also sends `tempo=` (50–150) to `setSeq.php`, `trans=`
(−24 to 24) and `pedal=` to `setPlayFunc.php`, `key_motion=` to `setPiano.php` and
`midi_in_delay=` and `local=` to `setMidiIO.php`. The pedal, key motion, delay and local
switches take `on` or `off`. See `play.js`, `service.js` and `settings.js`.
Server-side limits were not tested. **[app]**

`retMsg.php` **answers a dialog**. In `frame.js` the app sends the dialog's `key`
and the button pressed as `return`. Leave it alone when probing. **[app]**

### Read-only helpers **[app]**

`getDescription.php` · `getSysInfo.php` · `getManufacture.php` · `getKey.php` ·
`getDate.php?cmd=` · `getContentURL.php` · `getUSBFileExists.php?check=` ·
`getCoverArt.php?pfix=…` · `ondemand_CoverArt.php?songId=…`

### `putNoteOn.php` — makes a sound **[live]**

The Controller app uses this as a reachability check, but it is **not silent**: it audibly
plays a fixed chord. The request blocks for the duration, measured at 1.08 s.

It leaves transport state completely untouched — `current_info` is byte-identical before and
after — so unlike anything in §4 it can be used while a song is loaded or paused without
disturbing it. It takes no parameters.

---

## 6. Internal state files

`GET /ctrl/<name>.json`. The web app polls these; the intervals below are its own. **[app]**

| File | Interval | Verified | Contents |
|---|---|---|---|
| `master.json` | 500 ms | **[live]** | Main state blob — superset of `current_info` |
| `settings.json` | 500 ms | **[live]** | MIDI/audio I/O, network, timezone |
| `performance.json` | 500 ms | **[live]** | Per-channel volumes, play functions |
| `song.json` | on demand | **[live]** | Full song library (~302 KB here) |
| `idc.json` | on demand | **[live]** | Cloud/account state |
| `ondemand_status.json`, `ondemand_song.json`, `ondemand_playlist.json` | — | **[live]** | On-demand |
| `rlesson*.json`, `remotelive*.json` | 500–1000 ms | 404 when idle | Only exist while that mode runs |

`master.json` adds, over `current_info`: `seq` (`tempo`, `bar`, `sync`, `skip_space`, and
crucially **`song_pfix` + `song_id`**, the only place the current selection's library is
reported), `ab_repeat`, `repeat`, `vol.headphone`, `mute`, `re_rec`, a full `piano` block
(voice, reverb, metronome `met_*`, `key_motion`), `sbc` (headphone/USB/WLAN/LED/timer/
auto-off), `system` (`master_tune`, `login_passcode`, `demo`), `msgbox` (modals the piano
pushes at its client), `apictrl`, `radio` (§4), `login`, `firmware`. **[live]**

Keep raw state out of bug reports. `master.json` can carry the account email in
`login.username`. On 5.02.00, `settings.json` exposed the saved Wi-Fi password in
`psk`. **[live]** Treat `system.login_passcode` as private too. On 5.02.00,
`network-setting.js` checks it for `enable` to decide whether protection is on. **[app]**

**`apictrl.update_window` stamps the library, not the state.** It is a millisecond timestamp
on the piano's clock that moves when a reindex finishes, and nothing else seen so far moves
it — transport and volume changes move the top-level `update_time` instead. So a client
already polling `master.json` learns that song listings it holds are out of date without
fetching anything more. Established by watching both stamps: eight seconds of idle reads
changed neither; a `setRefreshDB.php` moved `update_time` twice and `update_window` once,
about five seconds in, in step with `song.json`'s `update` counter; a volume change moved
only `update_time`. **[live]**

`performance.json` carries the mixer (`tg` `audio` `voice` `omni_in` `omni_out` `digital_out`
`metronome` `rec_level` `rec_level_peak`) and `playfunc` (`trans` = transpose, `left_hand`,
`right_hand`, `pedal`). **[live]**

`song.json` is the controller UI's whole media database in one body (~0.9 MB at 1,968
songs): `album`, `song`, `playlist`, `psong`, `artist`, `genre` and `type` sections, plus an
`update` counter the firmware bumps on re-index. Songs are keyed by library prefix + id
(`d1`, `f3608`) — the same pair `master.json`'s `seq` block reports for the loaded song, so
the two join directly. Each song row carries `format`, drawn from the `type` vocabulary
(`SMF`, `SMFSOLO`, `SMFXG`, `SMF,MP3`, …): this is the field the web app's format badges
switch on (`frame.js: song_format()`), and the app disables its tempo slider exactly for the
audio-driven values (`play.js: updateTempoEnable()`), because a recorded backing track is
the master clock — the same reason a stopped audio song reports `seq.tempo` as `0` where a
MIDI song reports its scaling percentage. Album rows carry `coverart_path` under the HTTP
root. **[live]**

Album rows also carry `album_id`, `album_title` and `album_path`, and the ids are the ones
`get_album_list` reports. The titles agree where they are the user's own — a PC Sharing
Folder album is titled by its path on the share in both, and its `album_path` is that path
under `FromToPC/` — but not for the folders the firmware provides. A library's root album is
`(Root)` in the database and `""` in the listing, and My Recordings' two are `Temporary
Folder` and `Keep` in the database against `Recorded Songs` and `Kept Songs` in the listing.
Join the two sources on the id. That makes the database the fast
way to find a folder by name: on a share of 304 albums it was served in 0.3 s, where
`get_album_list&group=pc_sharing_folder` took 1.8 s every time. The file is being rewritten
for a moment during a reindex, and a read then can fail mid-body. **[live]**

---

## 7. Behaviours you only find on hardware

None of these are inferable from the interface. All were found by driving a real piano.

1. **There is no stop state.** `stop` sets `playback_status` to **`pause`** with
   `playback_position` `0`. Distinguish stopped from paused by position, or track it yourself.
2. **`power_status` has a third value: `wakeup`.** Waking goes `sleep → wakeup → on` and takes
   about **12 seconds**, during which commands are ignored. The HTTP API answers normally while
   asleep, so reachability says nothing about power state.
3. **State reads can come back truncated.** The state files are rewritten in place, so a poll
   can catch one part-written — seen as `current_info` cut off mid-field. Only ever observed
   while a song was playing; 160 reads on an idle piano were all clean. Retry.
4. **Payloads may carry a trailing `\n\0`.** A stable terminator, not a truncated read. Strip
   it; do not retry on it.
5. **State lags a command.** Reading straight after a `load_song` or reselect returns the
   *previous* song. Allow a short settle before trusting a post-command read.
6. **`master.json` truncates one repeat mode to 15 characters.** Setting `playlist_shuffle`
   reads back as `playlist_shuffl`, stably across repeated reads. The command is accepted
   correctly; only the state file is wrong. No other mode is long enough to be affected.
7. **An unplayable file silently resets the selection.** Loading a macOS `._`-prefixed
   AppleDouble stub from the PC Sharing Folder returned 200 and left the piano selected on
   `d`/1 — the first built-in song — rather than reporting an error.

   To reproduce you need such a stub actually present and indexed: copy a file to the share
   from macOS, then `GET /ctrl/setRefreshDB.php`, and the `._` companion will appear in
   `get_song_list&group=pc_sharing_folder` as a song in its own right. Delete the stub
   (`dot_clean -m "/Volumes/PC Sharing Folder"`) and reindex, and the behaviour goes with it —
   a `load_song` on the now-absent id is accepted, leaves the selection untouched, and still
   returns 200. So a stale id is a silent no-op; only an id backed by an unplayable *file*
   causes the reset.
8. **`load_song` does not stop what is playing.** It changes the sequencer's selection only.
   Restoring over a still-playing song leaves the piano audibly playing one thing while
   reporting another; stop first.
9. **Position resolution is ~1000 ms** and advances in real time during playback.
10. **`volume_up_main` / `volume_down_main` step by 10.**
11. **The sequencer drops what it is sent while it loads.** `load_song` answers at once; the
    load itself then takes about two seconds — `load` first showed in `current_info` 0.7–1.1 s
    after the command and cleared 1.3–2.0 s after it, for a plain MIDI file and an MP3-backed
    song alike. A seek or a `play` sent in that window answers 200 and is lost: the right
    song comes up, at the start, stopped. Sent after `load` had cleared, the same seek held
    and the same `play` played. Note that for the first half second or more the state files
    still show the state from *before* the load (§7.5), so "not `load`" straight after the
    command does not mean "loaded".
12. **The same goes for the second after `stop_radio`, and after `get_radio_channel_list`.**
    Both send the sequencer through a `load` of their own, with the same deafness (§4).
13. **Three reads that are not reads.** `get_radio_channel_list` stops the sequencer (§4),
    `putNoteOn.php` plays a chord (§5), and `setRefreshDB.php` reassigns song ids. Everything
    else spelled `get_*`, and the state files, are safe to poll.
14. **The sequencer daemon can wedge, and only a reboot clears it.** The piano goes on
    answering, and `load_song` still moves the selection — `song_pfix`, `song_id` and the
    title all change — but the load never completes: `current_info` reports a `song_length`
    of `0` (and sometimes `playback_status: load` for good), `seq.endtime` keeps the previous
    song's length, and every seek and every `play` is a silent no-op. Nothing is locked
    (`apictrl.exclusive_mode` is `no`), no modal need be up, and neither a reindex nor a
    standby cycle recovers it. `setRcs.php?status=reboot` does (§5).

    Seen four times on this unit: twice in August 2026 after ordinary playback, and twice in
    one session of hardware testing in September. What sets it off is **not established**
    (§9) — but both September incidents came during sequences that sent `stop` and
    `load_song` a few tens of milliseconds apart, the second with nothing else going on
    minutes after a clean reboot, while the same commands a second or more apart, many times
    that day and through a full test run afterwards, never did it. When
    `async_restore_playback` stops a song before loading another, it leaves a second
    between the commands. Calling `async_stop` and `async_play_song` separately adds no
    such delay. Leave at least a second yourself and allow for the load (§7.11).

    A narrower casualty of the same session: the `Connecting...` modal (§4) was once left up
    for good, blocking the piano's own interface, after a `play_radio` sent straight after a
    `load_song` and then a `stop_radio` while it may still have been connecting. Starting a
    channel, letting it connect, and stopping it cleared the modal.

### Errors — all confirmed HTTP 400 on the open API

Invalid command · unknown `group` · `_v` out of range · non-numeric `_v` · no command at all ·
`set_quiet_status` with neither flag.

**The 400s cover malformed arguments, not missing content.** A `song_id` or `album_id` that
does not exist is accepted and returns 200, doing nothing. Never treat a 200 from a
`load_*`/`play_*` call as proof that the thing you asked for was found — resolve ids from a
live listing, or read the state back afterwards (allowing for the lag in §7.5).

The internal `/ctrl/` endpoints do **not** behave this way: `setSong.php?repeat=nonsense`
returns 200 and silently keeps the previous value.

---

## 8. SMB — the PC Sharing Folder

The second way onto the piano, and the only way to add content: write a `.mid` to the share,
`GET /ctrl/setRefreshDB.php` to reindex, then play it by title. Everything here is **[live]**
against the same unit.

### The server is SMB1-only, and that decides your library

Two version numbers matter here and they are easy to conflate. **Samba 3.0.37** is the server
*software* the piano runs — a 2010 release, reported in the `IPC$` share comment. **SMB1**,
also called NT1, is the *protocol dialect* that software speaks. Samba did not gain SMB2 at
all until 3.6, so this server has no dialect newer than SMB1 to offer, and an SMB2
`NEGOTIATE` gets no reply: the socket is closed.

```
smbprotocol → SMBConnectionClosed: SMB socket was closed
pysmb       → connected, shares listed, files transferred
```

macOS agrees, reporting `SMB_VERSION SMB_1` for its own mount of the share (`smbutil
statshares -a`) even though the client offers SMB1/2/3.

So a client library has to still speak NT1. **`smbprotocol` supports 2.0.2 upwards and cannot
talk to this piano at all**; `pysmb` can, and negotiates SMB2 where a server offers it, so
choosing it costs nothing if a later firmware moves on. This is why `aiodisklavier` depends
on pysmb.

### Shares and access

| Share | |
|---|---|
| `PC Sharing Folder` | read-write, the one that matters |
| `ENSPIRE Controller` | read-only, the controller's own files |
| `IPC$` | the usual pipe; its comment is where the Samba version shows up |

On 5.02.00 the **PC Sharing Folder** was listed even without a USB stick.
Opening it then failed with `NT_STATUS_BAD_NETWORK_NAME`. With a stick in the front
socket the same guest could read and write. The share opens the stick's `FromToPC/`
folder, one level below its root. **[live]**

Stock firmware serves these to **guests**: a session was granted for `guest` with no password,
for a username that does not exist, and for an empty username alike, with full write access
each time. NTLMv2 and NTLMv1 both work. Treat the share as unauthenticated and the LAN as the
security boundary — the same trust model as the HTTP API.

### Behaviours worth knowing

- **NT status codes are conventional.** A missing leaf answers `0xC0000034`
  (`OBJECT_NAME_NOT_FOUND`), a missing parent `0xC000003A` (`OBJECT_PATH_NOT_FOUND`), creating
  a directory that exists `0xC0000035` (`OBJECT_NAME_COLLISION`), and removing a populated
  directory `0xC0000101` (`DIRECTORY_NOT_EMPTY`).
- **Timestamps are the time of the write, at one-second resolution**, and the piano's clock
  agrees with real time. So "the local file is newer than its copy" is a sound test for
  "changed since it was last sent" — which is what makes an incremental mirror possible
  without keeping a manifest on the share.
- **The indexer descends exactly two folder levels, and says nothing about the third.** This
  is the one that will cost you an afternoon. `<folder>/<subfolder>/song.mid` is indexed and
  the subfolder becomes an album; `<folder>/<sub>/<sub>/song.mid` is copied fine, lists fine
  over SMB, and never appears in the library — no error from the write, none from the
  reindex.

  Established by planting the same file at three depths and reindexing:

  | Path | Indexed |
  |---|---|
  | `ImpromptuApp/depthprobe/DEPTH2.mid` | yes — album `ImpromptuApp/depthprobe` |
  | `ImpromptuApp/depthprobe/lvl3/DEPTH3.mid` | no |
  | `ImpromptuApp/depthprobe/lvl3/lvl4/DEPTH4.mid` | no |

  A search for `DEPTH3` fuzzy-matched back to `DEPTH2`, confirming the deeper two were
  absent from the database rather than merely unlisted. A catalogue laid out as
  `<root>/maestro/<Composer>/*.mid` is one level too deep; flatten it to
  `<root>/<Composer>/*.mid`. With that done, 1297 files across 61 folders indexed as 61
  albums, and `get_song_list&group=pc_sharing_folder` returned all **1326** songs on the
  share in one response — that listing is not paginated or capped.
- **A folder holding songs is an album.** `get_album_list&group=pc_sharing_folder` reports
  each such folder with its path as the title, which is the only way to enumerate a large
  share by structure. Folders that contain nothing but other folders are not albums.
- **An audio file sharing a MIDI file's basename is that song's backing track, not a song.**
  Drop `song.mid` and `song.wav` in together and the firmware pairs them: the keys play the
  MIDI, the audio plays through the speakers. This is Yamaha's SMF+Audio, and it is what
  makes a transcription sound like the record rather than a piano reduction of it.

  The pairing is invisible in the listing, which is what makes it easy to miss. The share
  root here holds nine files — seven `.mid` and two `.mp3` — and indexes exactly **seven**
  songs. Neither MP3 appears on its own.

  Confirmed by adding one `.wav` beside an already-indexed `.mid` and reindexing:

  | | Songs in that folder | Reported `endtime` |
  |---|---|---|
  | `Patient.mid` alone | 21 | 187558 ms |
  | `Patient.mid` + `Patient.wav` | 21 | **190589 ms** |

  The song count did not move, so the WAV was not indexed separately — and the duration
  became the *audio* file's 190.6 s rather than the MIDI's 187.6 s, so it was not ignored
  either. **The audio drives the song length.** Both `.wav` (44.1 kHz, 16-bit stereo) and
  `.mp3` work.

  **The match is by name prefix, not equality.** With `Song (Live).mid`, `Song (Live).mp3`,
  `Song (Live) (filled).mid` and `Song (Live) (filled).mp3` in one folder, the filled song
  indexes but plays bare: its audio is claimed by `Song (Live).mid`, whose basename is a
  prefix of the audio's. Renaming the pair to `Song (Live, filled)` — so the original is no
  longer a prefix — pairs it. Confirmed 2026-09-05 by loading each variant and reading
  `duration_ms`: a paired song reports the audio's length, a bare one the MIDI's. A fresh
  reindex, a byte-different audio file, and audio-before-MIDI upload order all made no
  difference; the same files paired at once in a folder without the shorter-named sibling.
  So a variant of a song that has audio must not extend the original's basename.

  The trap: filter a mirror to `{".mid"}` and every transcription still copies, still
  indexes, and still plays — as a bare piano part with the band missing. Nothing reports it.
  `aiodisklavier`'s `PLAYABLE_SUFFIXES` includes audio for this reason, and
  `async_sync_directory` logs a warning if a MIDI is sent while its companion is filtered
  out.
- **Do not let macOS write to the share directly.** It leaves `._` AppleDouble companions
  beside every file, and the indexer treats those as songs — see §7.7 for what loading one
  does. Anything writing to this share should exclude them; `aiodisklavier` does by default.
- **Throughput is roughly 1 MB/s** over SMB1 on this LAN — 84.4 MB of MIDI in 87 s, about 15
  files a second, the per-file round trip dominating rather than the bytes. A single session
  carries one request at a time, so there is nothing to be gained by transferring in
  parallel on one connection. Re-scanning the same 1297 files to find nothing to do takes
  0.8 s, because it costs one directory walk rather than a stat per file.

---

## 9. Not established

Stated plainly rather than guessed at, because everything above is reproducible and these are
not:

- **What wedges the sequencer** (§7.14). Rapid back-to-back commands are the suspect, on the
  strength of two incidents; the two in August had no such excuse. Nor is it known whether a
  stranded `Connecting...` modal comes from `stop_radio` during a connect, from `play_radio`
  during a load, or from something else.
- **Which other values `playback_status` takes.** `play`, `pause`, `load` and `radio` have
  been seen. The sequencer also knows `record`, `ffs`, `frs`, `sync_play`, `nosong` and
  others, and whether the open API passes any of them on was not tried.
- **What `current_info` reports while the web app sits on the radio's channel list**
  (`radio.status: channel`). Only the web app enters that state.
- **Radio on any channel but the free one.** This account's subscription covered channel 1.
- **Recording.** `record`, `rec_wait`, `audio_rec_wait` and `smf_audio_rec_wait` appear in the
  web app but were deliberately never fired.
- **Value ranges** for most `/ctrl/` parameters. Only `set_volume_main` (0–100) was probed at
  its bounds.
- **`rlesson*` / `remotelive*` schemas.** Those files 404 unless the mode is running.
- **Behaviour with a passcode set.** This piano had none. `setPasscode.php` and `setLogin.php`
  exist and are unexplored.
- **How much carries over to other pianos.** On the second PRO grand (5.25.01),
  `set_quiet_status` switched between acoustic and quiet both ways. **[live]**
  The [piano report](https://github.com/reubenbijl/aiodisklavier/issues/1) covers reads.
  The sequencer behaviour in §7.14 has not been established on that version.

## Reproducing this

```bash
PIANO=192.168.1.50

curl -s "http://$PIANO/api/1.0/static_info"
curl -s "http://$PIANO/api/1.0/current_info"
curl -s "http://$PIANO/api/1.0/get_song_list?group=built_in_songs"

# Yamaha's own test page — drives the API live against your piano.
open "http://$PIANO/ctrl/api_test.html"

# What this library makes of your piano: read-only, silent, and made to be pasted into an
# issue. It prints the shape of the state files, not their contents.
python -m aiodisklavier "$PIANO"
```

Everything marked **[live]** in §4's radio section and §7.11–14 can be reproduced the same
way, but mind §7.14 first: leave a second between commands to the sequencer.
