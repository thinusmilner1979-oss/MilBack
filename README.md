# MilBack

**MilBack** backs up your files on Linux, to another disk or a network share.

The first screen is simple: choose what to back up, which disk, and when. The
backup is a folder with ordinary files, so you can read it on every PC, and
**Put files back** returns them to where they were. It never replaces a file
without keeping the one that was there.

Behind **Advanced** is the full engine, built for network shares that are slow,
flaky, or both.

### Features

* **Starts by itself** when a backup is due and its disk is connected, if you
  choose a schedule.
* **Finds your disk again**, also when it appears in another place. If it isn't
  connected, the backup waits for it.
* **Built for slow shares.** Parallel transfers hide network latency, and a
  local index lets repeat runs skip unchanged files without asking the
  destination about them.
* **Tells you where it is.** Every job is scanned before the first file is
  copied, naming each file it queues and why. Once the scan ends the total is
  known, so the progress that follows is a real fraction rather than a guess
  that moves backwards when a later job finds more work.
* **Resilient.** Block-level read retries, retries on directory listings, and
  interrupted transfers resume where they stopped instead of starting over.
* **Careful with deletions.** Mirror mode refuses to delete when a source
  scans as empty, when the scan reported errors, or when the deletions would
  exceed a configurable share of the backup.
* **Versioning.** Optionally keep replaced and removed files for a set number
  of days, as copies or as hardlinks.
* **Multi-profile management** with scheduling that catches up on runs missed
  while the machine was off.
* **Runs without the GUI** via a command line tool and a systemd timer.
* **Simple GUI** built with Python and PyQt6.

### Installing

Download the latest `.deb` from the [Releases](https://github.com/thinusmilner1979-oss/MilBack/releases)
page and install it with your package manager, then launch MilBack from the
application menu.

To run from source:

    pip install PyQt6
    python3 main.py

### Unattended backups

With the `.deb` package, scheduled backups start by themselves; the window doesn't
have to be open. Running from source, or on a server? See
[packaging/README.md](packaging/README.md).

    python3 cli.py --list                  # profiles and their last run
    python3 cli.py "My Profile" --dry-run  # show what would happen
    python3 cli.py "My Profile"            # run it
    python3 cli.py                         # run whatever is due

### Diagnosing a slow backup

    python3 milback_doctor.py

Measures metadata round-trip latency, directory listing cost and write speed
against your actual paths, and suggests how many parallel transfers to use.
On a high-latency share, metadata round trips usually dominate; turning on
**Fast incremental** and raising **Parallel transfers** is what helps.

### Where things live

| What | Where |
| --- | --- |
| Profiles | `~/.config/milback/backup_profiles.json` |
| File index | `~/.local/share/milback/index.sqlite3` |
| Run logs | `~/.local/share/milback/logs/` |
| Where the files came from | `.milback.json` beside the backup |
| Kept versions | `.milback-versions/` beside the backed up files |

### What it does not do

MilBack copies file contents, timestamps and permission bits. It is not a
system imaging tool: it does not preserve ownership, extended attributes,
hardlink structure, sparseness, or device nodes, and symlinked directories are
followed rather than recreated as links. A link to a folder that contains the
source itself, such as Wine's drive Z:, is not followed.

The backup isn't encrypted. Anyone who has the disk can read it.

### Tests

    python3 tests/test_engine.py
    python3 tests/test_schedule.py
    python3 tests/test_everyday.py

### Tech stack

* **Language:** Python 3
* **GUI Framework:** PyQt6
* **Platform:** Linux (Debian-based)
