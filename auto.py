"""Backups that start by themselves. A small timer of the user's own session looks
every few minutes; it only starts something when a backup is due and its disk is
connected. Nothing keeps running in between.

This file stays free of Qt, because it's what the timer runs most of the time."""
import fcntl
import json
import os
import subprocess
import time

import profiles
from index import STATE_DIR
from runlog import load_status

TIMER = "milback.timer"
TOLD = os.path.join(STATE_DIR, "told.json")
REMIND_AFTER = 14 * 86400


def lock():
    """Only one backup at a time. Returns None if one is running already; keep
    what it returns until the backup is done."""
    os.makedirs(STATE_DIR, exist_ok=True)
    f = open(os.path.join(STATE_DIR, "lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def _systemctl(*args):
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None


def timer_exists():
    return os.path.exists("/usr/lib/systemd/user/" + TIMER)


def timer_is_on():
    if not timer_exists():
        return False
    r = _systemctl("is-enabled", TIMER)
    return bool(r and r.stdout.strip() == "enabled")


def set_timer(on):
    """On only while there's a backup with a schedule."""
    if timer_exists():
        _systemctl("enable" if on else "disable", "--now", TIMER)


def tell(title, text, key=None, every=86400):
    """A notice on the desktop, and not the same one over and over."""
    try:
        with open(TOLD, encoding="utf-8") as f:
            told = json.load(f)
    except (OSError, ValueError):
        told = {}
    if key and time.time() - told.get(key, 0) < every:
        return
    try:
        subprocess.run(["notify-send", "-a", "MilBack", "-i", "milback", title, text], timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return
    if key:
        told[key] = time.time()
        with open(TOLD, "w", encoding="utf-8") as f:
            json.dump(told, f)


def run(run_profile):
    status = load_status()
    due = []
    for name, profile in sorted(profiles.load().items()):
        last = profiles.last_done(status.get(name))
        if not profiles.is_due(profile, last):
            continue
        profile = profiles.resolve(profile)
        if profiles.reachable(profile):
            due.append((name, profile))
        elif last and time.time() - last > REMIND_AFTER:
            days = int((time.time() - last) / 86400)
            tell("Connect your backup disk", f"The last backup was {days} days ago. It starts by itself when the "
                                             "disk is connected.", "away-" + name, 7 * 86400)
    if not due:
        return 0
    held = lock()
    if held is None:
        return 0
    from PyQt6.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication(["milback"])
    assert app is not None
    worst = 0
    for name, profile in due:
        tell("Backing up", "Don't disconnect the backup disk yet.")
        code = run_profile(name, profile, quiet=True)
        record = load_status().get(name, {})
        if not record.get("completed"):
            tell("The backup didn't work", "Open MilBack to see what went wrong.", "failed-" + name)
        elif code:
            tell("Backup done, but not everything",
                 "Some files couldn't be copied. Open MilBack to see which ones.", "partly-" + name, 7 * 86400)
        else:
            tell("Backup done", f"{record.get('files_copied', 0):,} new or changed files. "
                                "You can disconnect the disk.")
        worst = max(worst, code)
    return worst
