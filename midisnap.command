#!/bin/sh
# macOS launcher: double-click to pick a folder of MIDI files and start midisnap.
# From a terminal you can also pass the folder: ./midisnap.command /path/to/midi
HERE="$(cd "$(dirname "$0")" && pwd)"
LAST="$HOME/.midisnap-library"
if [ $# -eq 0 ]; then
  START="$HOME"
  [ -f "$LAST" ] && [ -d "$(cat "$LAST")" ] && START="$(cat "$LAST")"
  DIR="$(osascript - "$START" <<'OSA'
on run argv
  activate
  POSIX path of (choose folder with prompt "Choose a folder of MIDI files" default location (POSIX file (item 1 of argv)))
end run
OSA
)" || exit 0
  printf '%s' "$DIR" > "$LAST"
  set -- "$DIR"
fi
exec /usr/bin/env python3 -I "$HERE/midisnap.py" "$@"
