# Control a Disklavier from the shell

The package installs the `aiodisklavier` command. Start with a read.

```bash
aiodisklavier --host piano.local status
aiodisklavier --host piano.local search "Clair de lune"
```

Replace `piano.local` with your piano's hostname or IP address.
For repeated use, set `DISKLAVIER_HOST` in your shell. An explicit `--host` takes precedence.
Unset that variable before running the project's tests, since it also enables hardware tests.

Place global options before the command. Use `aiodisklavier --help` or add `--help` to any subcommand.

## Confirm changes

The CLI asks before changing piano state, sounding notes, fetching radio channels or writing to the share.
It also asks before replacing an existing download.
Check the piano and lower its volume before starting playback. Acoustic mode can move keys and strike strings.

In a script, pass `--yes` before the command to confirm that operation.
Without a terminal, unconfirmed operations fail before connecting.
Read-only commands and sync previews need no confirmation.

Use one address for each piano. The CLI coordinates sequencer requests by user, host and HTTP port.
It uses a lock and timestamp under `$XDG_CACHE_HOME/aiodisklavier`, defaulting to `~/.cache/aiodisklavier`.
A competing request can fail while another command is in flight.
Other computers, addresses, users and controller apps cannot share this protection.
Power, volume, mode and the test chord bypass the sequencer lock.
Avoid switching power while loading music.

The CLI leaves at least one second between requests to the sequencer.
It waits for loading to finish and checks again after the last command.
If loading stalls or a loaded song has zero duration, stop issuing commands.
Inspect `status` before doing anything else. See the [sequencer precautions].

## Read state and browse music

```text
info
status [--extended]
probe [--no-share]
search QUERY [--limit N] [--radio]
songs GROUP [--album ID]
albums GROUP
playlists GROUP
items GROUP PLAYLIST_ID
library lookup PREFIX ID
library dump
library refresh
```

- `info` shows identity and firmware. `status` shows playback, volume, power and quiet mode.
- `status --extended` adds repeat, tempo, metronome, headphones and library details.
- `probe` produces the same redacted report as `python -m aiodisklavier HOST`.
- `search` ranks songs and playlists without playing them. It returns up to 20 results by default.
- `library lookup` uses the database prefix and numeric ID, such as `d 1` for `d1`.
  The `audio_path` and `midi_path` fields identify its files when available.
- `library dump` includes private titles and paths. Keep it out of bug reports.
- `library refresh` reindexes the PC Sharing Folder and waits for the library timestamp to change.
  Reindexing can reassign IDs. Repeat your search after it finishes.

Song and album groups are `built-in`, `built-in-playlist`, `my-songs`, `recordings`, `shared` and `downloaded`.
Playlist and item groups are `demo` and `user`. Use the item ID from `items` to select a playlist entry.

## Play a selection

For example, if search returns a song in group `shared` with ID 7, cue it first.

```bash
aiodisklavier cue song shared 7
aiodisklavier status
aiodisklavier play
```

`play` alone resumes playback. The following forms select music and start it.

```text
play song GROUP ID [--single]
play title QUERY [--single]
play album GROUP ID
play playlist GROUP ID
play item GROUP ID
play genre GENRE [--select top|random]
```

`play title` plays the piano's best guess immediately. Use `search` to choose among candidates yourself.
Add `--single` to stop after one song. Use `play genre --help` for genre names.
Replace `play` with `cue` and omit `--single` to load a selection without starting it.
Cueing does not silence music already playing.

```text
pause | stop | toggle | next | prev | restart
seek POSITION
volume [0..100|up|down]
power [on|off]
mode [acoustic|quiet]
repeat [MODE]
```

- `stop` rewinds. `seek` takes absolute seconds or minutes and seconds, such as `90.5` or `1:30.500`.
- Omit a setting's argument to read it. Volume steps are ten units.
- `power off` requests standby. Wait for `power` to report `on` after waking.
- Headphone mode is read-only. See `repeat --help` for repeat and shuffle modes.

## Play a YouTube recording

Install the extra from a checkout with `python -m pip install '.[youtube]'`.
For a release containing this command, use `python -m pip install 'aiodisklavier[youtube]'`.
The base package includes the launcher. The extra supplies yt-dlp and its YouTube support.
Install FFmpeg with `ffprobe` and a [supported JavaScript runtime][runtime] such as Deno or Node.js on your computer.

Connect a USB stick to the piano and check its volume. Use a video URL or search terms.

```bash
aiodisklavier-youtube --host piano.local 'https://youtu.be/BNMKGYiJpvg'
aiodisklavier-youtube --host piano.local "Nina Simone Feeling Good"
```

The computer downloads one video's audio or the first YouTube search result.
It ignores playlist context and skips live streams.
Check the selected filename and size before confirming the upload and playback.
Use `DISKLAVIER_HOST` instead of `--host` if you prefer. Scripts require `--yes`.

- The player prefers [ENSPIRE audio formats][formats] and keeps compatible MP3 and WAV files unchanged.
  FFmpeg converts other audio to 44.1 kHz, 16-bit stereo PCM WAV, about 10.6 MB per minute.
  Mono audio goes to both channels. The command applies no gain or normalization and leaves the piano volume alone.
- The recording stays in the `YouTube` subfolder of the PC Sharing Folder.
  Filenames include the video ID and a short checksum. A changed recording gets a separate file.
  The player reuses an existing file only if the bytes match.
- A new upload triggers a library refresh, which can reassign song IDs.
  The player checks for one audio-only entry without a MIDI part.
  If the piano cannot identify the uploaded file as audio alone, playback is cancelled.
- Playback replaces the current selection and stops after one track.
  The command exits when the piano confirms playback. Use `aiodisklavier --host piano.local stop` to stop early.

## Radio and notifications

```text
radio list
radio play CHANNEL_ID
radio stop
notify song GROUP ID [--volume N] [--no-restore] [--wait-timeout SECONDS]
notify title QUERY [--volume N] [--no-restore] [--wait-timeout SECONDS]
test-chord
```

**Both `radio list` and `search --radio` can stop playback or rewind a paused song.**
Radio uses Yamaha's online service. Use `radio stop` to return to local playback.

A notification plays one song and tries to restore the previous playback or radio channel.
Another CLI sequencer command during the notification cancels playback restoration.
After an intervening stop, the CLI restores volume only if playback stopped and the temporary level remains unchanged.
Temporary volume is normally restored even with `--no-restore`.
A stalled load blocks further writes and can leave the temporary volume in place.
Check volume and playback after a failure.
The default wait timeout is 30 seconds. The fixed, audible test chord leaves the sequencer alone.

## Work with files

```text
share list
share ls [PATH] [-r]
share stat PATH
share exists PATH
share mkdir PATH
share put LOCAL REMOTE
share get REMOTE LOCAL
share mv SOURCE DESTINATION
share rm PATH [-r]
share rmdir PATH
share sync LOCAL [REMOTE] [--apply] [--prune] [--exclude GLOB]
           [--suffix EXT | --all-files] [--continue-on-error]
```

`share list` lists shares. Other commands default to the PC Sharing Folder with guest access.
Put SMB options after `share` and before the operation.
Use `--share NAME`, `--smb-port PORT`, `--username NAME` and `--ask-password` as needed.
Only use SMB1 on a trusted network.

Give complete destination filenames for `put` and `get`.
Use `ls -r` for a recursive listing and `rm -r` to delete a whole tree.
`mkdir` creates missing parents. `rmdir` removes an empty directory.

Preview a sync, check the paths, then apply it. Refresh separately after making changes.

```bash
aiodisklavier share sync ~/Music/Disklavier Concerts
aiodisklavier share sync ~/Music/Disklavier Concerts --apply
aiodisklavier library refresh
aiodisklavier songs shared
```

Sync includes playable files and companion audio by default.
Repeat `--suffix` to select extensions or use `--all-files` for all types.
Repeat `--exclude` to add exclusions. Quote shell patterns like `'draft*'`.
The piano only indexes two directory levels.

**Pruning deletes remote entries missing from the filtered source, including exclusions.**
Omitting the destination targets the share root.
Preview with `--prune` before using `--prune --apply`.
`--continue-on-error` collects upload failures and still returns a failure status.

## Use in scripts

```bash
aiodisklavier --json status | jq '.volume'
aiodisklavier --json search "Debussy" | jq '.[].title'
```

`--json` writes one JSON value to stdout. Status times are in milliseconds.
Progress, confirmations and errors go to stderr. `--quiet` hides acknowledgements and progress.
`--verbose` adds diagnostics. Use `--port` for HTTP and `--timeout` for the request timeout in seconds.

Exit codes are 0 for success, 1 for refusal or operational failure, 2 for usage errors and 130 for interruption.
`share exists` also returns 1 for a missing file. Empty searches succeed.
The diagnostic probe records individual failures in its report.

[sequencer precautions]: ../CONTRIBUTING.md#the-sequencer-can-wedge
[formats]: https://faq.yamaha.com/uk/s/article/000029142?language=en_US
[runtime]: https://github.com/yt-dlp/yt-dlp/wiki/EJS
