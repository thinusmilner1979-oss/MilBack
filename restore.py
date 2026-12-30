"""Putting files back. A backup is a folder with ordinary files, so this only has
to know what belongs where, and never to lose what's there now."""
import os
import shutil
import time

from PyQt6.QtCore import QThread, pyqtSignal

import places
from engine import PART_SUFFIX, SNAPSHOT_DIR, VERSIONS_DIR, human

KEEP_CURRENT = "keep"          # only bring back what's missing
REPLACE = "replace"            # the backup's version; the current one gets another name


def hidden(name):
    return name in (VERSIONS_DIR, SNAPSHOT_DIR, places.MANIFEST) or name.endswith(PART_SUFFIX)


def versions(path):
    """Older versions of a file in the backup: [(day, path)], newest first."""
    root = os.path.join(os.path.dirname(path), VERSIONS_DIR)
    try:
        days = sorted((d for d in os.listdir(root)), reverse=True)
    except OSError:
        return []
    return [(day, p) for day in days
            if os.path.isfile(p := os.path.join(root, day, os.path.basename(path)))]


def home_of(path, backup, manifest):
    """Where a file or folder in the backup came from."""
    inside = os.path.relpath(path, backup)
    best = None
    for entry in manifest.get("folders", []):
        folder = entry["folder"]
        if inside == folder or inside.startswith(folder + os.sep):
            if best is None or len(folder) > len(best["folder"]):
                best = entry
    if best is None:
        return None
    rest = os.path.relpath(inside, best["folder"])
    source = places.full(best["from"])
    return source if rest == "." else os.path.join(source, rest)


def another_name(path):
    stem, ext = os.path.splitext(path)
    day = time.strftime("%Y-%m-%d")
    n = 1
    while True:
        extra = f" (before restoring {day}{'' if n == 1 else f', {n}'})"
        if not os.path.lexists(stem + extra + ext):
            return stem + extra + ext
        n += 1


class RestoreWorker(QThread):
    progress = pyqtSignal(str, int, int)            # what, done, total
    done = pyqtSignal(object)

    def __init__(self, pairs, clash=KEEP_CURRENT):
        """pairs: [(path in the backup, path to put it)], files or folders."""
        super().__init__()
        self.pairs, self.clash = pairs, clash
        self.is_running = True
        self.result = {"restored": 0, "same": 0, "kept": 0, "renamed": 0, "errors": []}

    def stop(self):
        self.is_running = False

    def _files(self):
        for source, target in self.pairs:
            if os.path.isfile(source):
                yield source, target
                continue

            def trouble(e):
                self.result["errors"].append(f"{e.filename}: {e.strerror}")
            for root, dirs, files in os.walk(source, onerror=trouble):
                dirs[:] = [d for d in dirs if not hidden(d)]
                there = os.path.normpath(os.path.join(target, os.path.relpath(root, source)))
                if not files and not dirs:
                    yield None, there
                for name in files:
                    if not hidden(name):
                        yield os.path.join(root, name), os.path.join(there, name)

    def run(self):
        try:
            self._work()
        except Exception as e:  # the window must always hear that it's over
            self.result["errors"].append(str(e))
        self.result["stopped"] = not self.is_running
        self.done.emit(self.result)

    def _work(self):
        self.progress.emit("Looking at the backup", 0, 0)
        files = list(self._files())
        if not self._room(files):
            return
        for n, (source, target) in enumerate(files):
            if not self.is_running:
                return
            if n % 20 == 0:
                self.progress.emit(os.path.basename(target), n, len(files))
            try:
                if source is None:
                    os.makedirs(target, exist_ok=True)
                else:
                    self._one(source, target)
            except OSError as e:
                self.result["errors"].append(f"{target}: {e.strerror}")

    def _room(self, files):
        need = {}
        for source, target in files:
            if source is None or (self.clash == KEEP_CURRENT and os.path.lexists(target)):
                continue
            there = target
            while not os.path.isdir(there):
                there = os.path.dirname(there)
            device = os.stat(there).st_dev
            size, _ = need.get(device, (0, there))
            need[device] = (size + os.path.getsize(source), there)
        for size, there in need.values():
            free = shutil.disk_usage(there).free
            if size > free:
                self.result["errors"].append(
                    f"There isn't enough room: this needs {human(size)}, and there is {human(free)} free.")
                return False
        return True

    def _one(self, source, target):
        st = os.stat(source)
        if os.path.lexists(target):
            try:
                now = os.stat(target)
                same = now.st_size == st.st_size and abs(now.st_mtime - st.st_mtime) <= 2
            except OSError:
                same = False
            if same:
                self.result["same"] += 1
                return
            if self.clash == KEEP_CURRENT:
                self.result["kept"] += 1
                return
        os.makedirs(os.path.dirname(target), exist_ok=True)
        part = target + PART_SUFFIX
        try:
            # Complete before anything that's there now is touched.
            shutil.copy2(source, part)
            if os.path.lexists(target):
                os.rename(target, another_name(target))
                self.result["renamed"] += 1
            os.replace(part, target)
        finally:
            if os.path.exists(part):
                os.remove(part)
        self.result["restored"] += 1
