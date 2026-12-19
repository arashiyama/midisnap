# midisnap

Browse, audition, analyse and tag a folder of MIDI files, in your browser.

Point it at a folder (a chord-pack collection, a loop library, your own sketches) and it
gives you a searchable list. Select a file to see and hear a quick "snapshot" of it, then
tag it so you can find it again.

- **See it:** piano roll with the chord names and Roman numerals underneath.
- **Hear it:** plays the first few bars through a built-in synth. No plug-ins or sound fonts.
- **Analyse it:** key, tempo, time signature, length, range, chord progression, and
  detected labels such as `7th chords`, `diatonic` or `2-chord vamp`.
- **Tag it:** your own tags, favourites and a free-text note per file, with bulk tagging
  and CSV export.

## Requirements

- Python 3.9 or later. Standard library only, nothing to install.
- A current browser (Chrome, Safari, Firefox, Edge).

## Usage

```sh
python3 midisnap.py /path/to/midi/folder
```

This scans the folder and its subfolders, then opens `http://127.0.0.1:8765/`.
With no folder given it uses the current directory.

| Option | Meaning |
|---|---|
| `--port N` | Port to serve on (default 8765; the next free port is used if it is taken) |
| `--no-open` | Do not open the browser |

On macOS you can instead double-click `midisnap.command` and choose the folder in a dialog.
It remembers the last folder in `~/.midisnap-library`.

## Keyboard

| Key | Action |
|---|---|
| `↑` `↓` (or `k` `j`) | Previous / next file |
| `Space` | Play / stop the sample |
| `Enter` | Play the whole file |
| `T` | Type a tag |
| `1`–`9` | Toggle your nine most-used tags |
| `F` | Favourite |
| `/` | Search |

Clicking the piano roll plays from that point. Search matches file names, chords, Roman
numerals, keys, detected labels, your tags and your notes; every word must match.

## Where your data lives

midisnap never modifies your MIDI files. Tags, notes and favourites are written to a single
file, `midisnap-tags.json`, in the top of the library folder, keyed by each file's path
relative to that folder:

```json
{
 "version": 1,
 "files": {
  "jazz/C/01 The ii-V-I.mid": { "tags": ["warm", "verse"], "note": "", "fav": true }
 }
}
```

Because the keys are paths, renaming or moving a MIDI file detaches its tags. Volume, sound
and sample length are remembered by the browser.

## How the analysis works, and its limits

- **Chords** are read from the notes sounding together and matched against a table of chord
  shapes (triads, 6ths, 7ths, sus, extended and altered chords, power chords). Melodic or
  arpeggiated files are read per half bar instead. Rootless voicings are named after the
  notes actually present.
- **Key** combines a pitch-class profile (Krumhansl-Schmuckler) with the chords: which chord
  the file starts and ends on, and how much time is spent on the tonic chord. A short
  progression is often genuinely ambiguous between relative major and minor, so treat the
  result as an estimate; the panel says how confident it is.
- **Key hints from names:** if a file sits in a folder named after a key (`C`, `Ab`,
  `F# minor`), or its file name contains one (`pad_Cmin.mid`), that tonic is trusted and
  only major/minor is worked out from the notes.
- **Drums** (channel 10) are ignored in the analysis and muted in playback.
- Folders whose names start with `.` or `_` are skipped. Files over 8 MB and SMPTE-timed
  files are listed as unreadable.

## Security

The server binds to `127.0.0.1` only, reads only MIDI files under the folder you gave it,
and writes only `midisnap-tags.json`.

## Licence

MIT. See [LICENSE](LICENSE).
