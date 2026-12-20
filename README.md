# midisnap

Browse, audition, analyse and tag a folder of MIDI files, in your browser.

Point it at a folder (a chord-pack collection, a loop library, your own sketches) and it
gives you a searchable list. Select a file to see and hear a quick "snapshot" of it, then
tag it so you can find it again.

- **See it:** piano roll with the chord names and Roman numerals underneath.
- **Hear it:** plays the first few bars through a built-in synth. No plug-ins or sound fonts.
- **Analyse it:** key, tempo, time signature, length, range and chord progression.
- **Auto-tag it:** every file is labelled with what it finds, from `7th chords` and
  `2-chord vamp` to `12-bar blues`, `Andalusian cadence` and `syncopated`.
- **Tag it:** your own tags, favourites and a free-text note per file, with bulk tagging
  and CSV export.
- **Animate it:** turn a file's block chords into an ostinato or arpeggio, hear it straight
  away, and save the result as a new MIDI file.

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

## Auto-tagging

Every file gets a set of detected tags when the library is scanned. They are worked out
from the notes each time, never written to your tags file, so they improve when the
analyser does. The tag menu in the header filters the list by any one of them (or by one
of your own tags) and shows how many files carry it. Clicking a detected tag on a file
does the same; double-clicking copies it into your own tags.

| Group | Tags |
|---|---|
| Basics | key, `major` / `minor`, `diatonic` / `chromatic`, tempo and `slow` / `mid-tempo` / `fast`, time signature, length |
| Chord types | `triads`, `7th chords`, `6th chords`, `add9`, `extended chords`, `altered chords`, `sus chords`, `diminished`, `augmented`, `power chords`, `slash chords` |
| Named progressions | `axis progression` (I-V-vi-IV and its rotations), `doo-wop changes` (I-vi-IV-V), `Pachelbel`, `royal road` (IV-V-iii-vi), `Andalusian cadence`, `aeolian vamp` (i-VII-VI-VII), `ii-V-I`, `I-IV-V`, `turnaround` (I-vi-ii-V), `12-bar blues`, `circle of fifths` |
| Harmonic colour | `borrowed chords`, `mixolydian colour`, `lydian colour`, `dorian colour`, `phrygian colour`, `Neapolitan`, `harmonic minor`, `picardy third`, `secondary dominants`, `tritone substitution` |
| Bass and shape | `descending bass`, `ascending bass`, `pedal bass`, `ends on tonic`, `ends on dominant`, `slow harmony`, `busy harmony`, `2-chord vamp`, `block chords` / `melodic` |
| Playing | `quantised` / `humanised timing`, `triplets`, `syncopated`, `fixed velocity` / `dynamic`, `low register` / `high register`, `close voicings` / `wide voicings` |

The harmonic tags depend on the detected key: a loop read in the relative key gets the
tags of that key. There are no mood tags such as "dark" or "uplifting", because nothing
in the notes settles them; tag those yourself.

## Ostinato generator

Chord-pack files are usually one held chord per bar. The Ostinato row above the piano roll
re-plays each chord's own notes as a moving part. Three choices are independent, so they
combine freely:

| Control | Options |
|---|---|
| Note order | Up, Down, Up / Down, Up & Down (repeat ends), Alberti, Low pedal, High pedal, Octaves, Converge, Diverge, Leap, Rollercoaster, Grab, Collapser, Ba-Boom, Random, Block chords (rhythm only) |
| Rhythm | Straight, Off-beats, Gallop, Tresillo 3-3-2, Habanera, Cinquillo, Zarjazz (3-3-3-3-4), Son clave 3-2 |
| Step length | 1/4, 1/8, 1/8 triplet, 1/16, 1/16 triplet |
| Notes used | Chord notes only, Chord + octave, 2 octaves, 3 octaves |
| Length | How much of each step a note fills |
| Funky | 0 to 10 bears (see below) |

How it behaves:

- Patterns index the chord's notes from lowest to highest as they are voiced in the file,
  so four- and five-note voicings work the same way as triads.
- The pattern restarts at every chord change.
- In a rhythm, a rest does not use up a note: the next sounding step plays the next note.
- The first step of a bar is accented, other beats are medium, off-beats are soft.
- Random is repeatable: the same file and settings always give the same notes.

### Funk is measured in bears

The **funky** slider runs from 0 to 10 bears. It never changes which notes are chosen, only
how they are placed and played, and each stage joins in at a threshold and grows from there:

| From | What changes |
|---|---|
| 1 bear | Notes get shorter (down to 40% of their set length at 10 bears) and the downbeat gets louder while everything else gets quieter |
| 3 bears | Weak sixteenth notes are swung, up to a 58/42 split |
| 5 bears | Some off-beat notes become quiet ghost notes |
| 7 bears | Some off-beat notes are left out |
| 9 bears | Some on-beat notes are pushed a sixteenth early |

Ghosts, gaps and pushes are chosen by a fixed sequence per file, so the same settings always
give the same result, and adding bears only ever adds to what was already there. Swing needs
a 1/16 step length; at coarser settings the bears mostly tighten and accent.

**Save MIDI** downloads the ostinato as a standard MIDI file (format 0, 480 ticks per
quarter note) named after the source file and the settings. If the source file changes
tempo, the saved file uses its first tempo throughout. Files in which no chords are
detected (melodies, drums) cannot be used as a source.

## Dragging MIDI out

The **⠿ Drag MIDI** handle next to the play buttons can be dragged to the Finder, the
desktop or a DAW. It carries the ostinato when one is switched on, and the original file
otherwise. This relies on a Chrome and Edge feature for dragging downloads out of a page;
Safari and Firefox do not support it, so use **Save MIDI** there. Whether a particular DAW
accepts the drop directly depends on the DAW; dropping on the Finder or desktop first always
works where the handle does.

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
