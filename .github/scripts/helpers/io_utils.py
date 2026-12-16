"""Shared file-write helpers (Finding #1: delete duplicate copies).

atomic_write_json was defined 11 times across the repo (7 prod, 4 one_time),
with small drift: some opened the temp file without encoding="utf-8", one had a
stray inner `import os`, and the default indent was 2 in prod but None in the
backtest/cache writers. This is the single copy; import it, do not re-define.

The canonical default is indent=2 (what every prod caller expected). Callers
that want compact output (the one_time cache writers) pass indent=None
explicitly, so their files stay byte-identical to before this centralization.
"""

import json
import os
import shutil
import sys


def sanity_check_or_abort(previous, new_data, count, noun, threshold=0.8):
    """Refuse to overwrite a good output file with one covering substantially
    LESS than the previous run - the backstop for any failure mode the input
    checks didn't catch, known or not. Aborts (sys.exit(1), keeping the old
    file on disk) when the new count is more than (1 - threshold) below the old.

    `count` is a one-argument function that returns the "size" of an output
    object, so each caller counts in its own unit (player_hub counts
    players+goalies; schedule_analysis sums each team's game count). `noun`
    names that unit in the abort message ("players/goalies", "total team-games").

    A missing/empty previous file, or one whose old count is 0, means there is
    nothing to compare against - a first run is allowed through at any size.
    """
    if not previous:
        return
    old_total = count(previous)
    if old_total == 0:
        return
    new_total = count(new_data)
    if new_total < old_total * threshold:
        pct = new_total / old_total
        print(f"\nABORTING: new file would have {new_total} {noun} vs. the previous "
              f"{old_total} ({pct:.0%}) - more than {int((1 - threshold) * 100)}% fewer. "
              "Keeping the previous file on disk instead of committing a gutted one.")
        sys.exit(1)


def atomic_write_json(path, data, indent=2):
    """Write JSON via temp-file + rename, so a process kill mid-write can never
    truncate the file on disk: the old file (if any) stays intact until the new
    one is fully written and swapped in. Keeps one rolling backup (path+'.bak')
    of the last known-good version.

    indent: 2 (default, pretty) or None (compact) - pass None for cache files
    that don't need to be human-readable.

    Finding #65: the backup is taken by COPYING the current file to '.bak'
    first, then the new file is swapped in with a single os.replace(). So
    `path` is never absent for even an instant (a reader always sees either
    the old or the new file), and a crash can never leave only a '.bak' with
    no `path`. The previous version did `os.replace(path, path+'.bak')`
    BEFORE the final swap, which left `path` missing in the gap and - if
    killed there - lost the live file entirely.
    """
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent)
    if os.path.exists(path):
        # Copy (not move) the good file aside, so `path` stays in place.
        shutil.copy2(path, path + ".bak")
    os.replace(tmp_path, path)
