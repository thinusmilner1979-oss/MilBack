"""The first screen: what to back up, where to, and when. Everything that needs
explaining is behind "Advanced"; this uses the same profiles and engine."""
import os
import subprocess
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame,
                             QGridLayout, QHBoxLayout, QLabel, QMessageBox,
                             QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget)

import auto
import look
import places
import profiles as profile_store
from engine import MODE_INCREMENTAL, VERSION_KEEP, BackupWorker, human
from runlog import load_status

NAME = "My files"
FOLDERS = [("Documents", "DOCUMENTS"), ("Pictures", "PICTURES"), ("Music", "MUSIC"),
           ("Videos", "VIDEOS"), ("Desktop", "DESKTOP"), ("Downloads", "DOWNLOAD")]
APPS = "Settings, bookmarks and e-mail of your apps"
# With "Settings": what's in the home folder and starts with a dot, except what
# an app makes again by itself, games, and the bin.
NOT_THESE = [".cache", ".local/share/Trash", ".local/share/milback", ".thumbnails", ".wine/dosdevices",
             ".var/app/*/cache", ".local/share/Steam", ".local/share/flatpak", ".local/share/gvfs-metadata",
             ".local/share/containers", ".gvfs", ".dbus", ".Xauthority", ".ICEauthority", ".xsession-errors*",
             "*.sock", "lock", ".parentlock", "SingletonLock", "SingletonSocket", "SingletonCookie"]
TIMES = [("Only when I choose “Back up now”", "Manual"), ("Every day", "Daily"), ("Every week", "Weekly")]


def when(stamp):
    day = time.strftime("%Y-%m-%d", time.localtime(stamp))
    clock = time.strftime("%H:%M", time.localtime(stamp))
    if day == time.strftime("%Y-%m-%d"):
        return f"today at {clock}"
    if day == time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)):
        return f"yesterday at {clock}"
    return time.strftime("%A %-d %B %Y", time.localtime(stamp)) + f" at {clock}"


def in_words(record):
    """What went wrong, for someone who doesn't want to read a log."""
    if not record:
        return ""
    problems = record.get("problems") or []
    text = " ".join(problems)
    if "NOT ENOUGH ROOM" in text:
        return "There isn't enough room on the disk, so nothing was copied."
    if "DESTINATION MISSING" in text:
        return "The backup disk wasn't connected."
    if "SOURCE MISSING" in text:
        return "One of the folders to back up isn't there any more: " + problems[0].split(": ", 1)[-1]
    if record.get("stopped_early"):
        return "It was stopped before it was done. It continues where it was the next time."
    n = record.get("files_failed", 0) + record.get("scan_errors", 0)
    if n:
        return f"{n:,} file{'s' if n != 1 else ''} or folders couldn't be copied. The rest is safe."
    return ""


class SimpleWindow(QWidget):
    advanced = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("MilBack")
        self.setWindowIcon(QIcon.fromTheme("milback"))
        self.resize(720, 720)
        self.worker = self.lock = None
        self.total = 0
        self.disks = []
        self.loading = True
        self.profiles = profile_store.load()
        self.build()
        self.load()
        self.loading = False
        self.refresh()
        self.watch = QTimer(self, interval=3000)
        self.watch.timeout.connect(self.look_for_disks)
        self.watch.start()
        if not auto.timer_exists():
            self.clock = QTimer(self, interval=60000)
            self.clock.timeout.connect(self.start_if_due)
            self.clock.start()

    def start_if_due(self):
        data = self.profiles.get(NAME) or {}
        if self.worker is None and self.destination() and \
                profile_store.is_due(data, profile_store.last_done(load_status().get(NAME))):
            self.start()

    # --- the screen
    def build(self):
        look.apply(self)
        page = QWidget(objectName="page")
        box = QVBoxLayout(page)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(10)

        title = QLabel("Back up your files", objectName="title")
        box.addWidget(title)

        card = QFrame(objectName="card")
        inside = QVBoxLayout(card)
        inside.setContentsMargins(18, 16, 18, 16)
        self.state = QLabel(objectName="heading", wordWrap=True)
        self.detail = QLabel(objectName="soft", wordWrap=True)
        inside.addWidget(self.state)
        inside.addWidget(self.detail)
        self.bar = QProgressBar(visible=False, textVisible=False)
        inside.addWidget(self.bar)
        row = QHBoxLayout()
        self.go = QPushButton("Back up now", objectName="main")
        self.go.clicked.connect(self.start)
        self.halt = QPushButton("Stop", visible=False)
        self.halt.clicked.connect(self.stop)
        self.back = QPushButton("Put files back…")
        self.back.clicked.connect(self.restore)
        for b in (self.go, self.halt, self.back):
            row.addWidget(b)
        row.addStretch()
        inside.addLayout(row)
        box.addWidget(card)

        self.choices = QWidget()
        c = QVBoxLayout(self.choices)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(8)
        c.addWidget(QLabel("What", objectName="heading"))
        grid = QGridLayout()
        self.ticks = {}
        for n, (name, kind) in enumerate(FOLDERS):
            tick = QCheckBox(name)
            tick.toggled.connect(self.changed)
            self.ticks[places.own_folder(kind, name)] = tick
            grid.addWidget(tick, n // 3, n % 3)
        c.addLayout(grid)
        self.apps = QCheckBox(APPS)
        self.apps.setToolTip("Firefox, Thunderbird, and how you've set up your desktop.")
        self.apps.toggled.connect(self.changed)
        c.addWidget(self.apps)
        self.more = QVBoxLayout()
        c.addLayout(self.more)
        add = QPushButton("Another folder…")
        add.clicked.connect(self.add_folder)
        c.addWidget(add, alignment=Qt.AlignmentFlag.AlignLeft)

        c.addWidget(QLabel("Where", objectName="heading"))
        self.where = QComboBox()
        self.where.activated.connect(self.where_chosen)
        c.addWidget(self.where)
        self.where_note = QLabel(objectName="soft", wordWrap=True)
        c.addWidget(self.where_note)

        c.addWidget(QLabel("When", objectName="heading"))
        self.time = QComboBox()
        for text, kind in TIMES:
            self.time.addItem(text, kind)
        self.time.activated.connect(self.changed)
        c.addWidget(self.time)
        self.time_note = QLabel(objectName="soft", wordWrap=True)
        c.addWidget(self.time_note)
        box.addWidget(self.choices)

        box.addStretch()
        note = QLabel("Files that you change or delete stay in the backup: older versions for 30 days, deleted files "
                      "until you remove them there yourself. The backup isn't locked, so keep the disk somewhere safe.",
                      objectName="soft", wordWrap=True)
        box.addWidget(note)
        adv = QPushButton("Advanced…", flat=True)
        adv.clicked.connect(self.advanced.emit)
        box.addWidget(adv, alignment=Qt.AlignmentFlag.AlignLeft)

        scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    # --- the settings: a normal profile, with a few things of this screen in it
    def load(self):
        data = self.profiles.get(NAME) or {}
        self.mine = dict(data.get("simple") or {
            "folders": [p for p in self.ticks if os.path.isdir(p) and p != places.own_folder("DOWNLOAD", "Downloads")],
            "apps": True, "disk": {}})
        chosen = set(map(places.full, self.mine["folders"]))
        for path, tick in self.ticks.items():
            tick.setEnabled(os.path.isdir(path))
            tick.setChecked(path in chosen)
        self.apps.setChecked(self.mine.get("apps", True))
        self.extra = sorted(p for p in chosen if p not in self.ticks)
        self.show_extra()
        self.time.setCurrentIndex(max(0, self.time.findData(data.get("sched_type", "Manual"))))
        self.look_for_disks()

    def folders(self):
        return [p for p, tick in self.ticks.items() if tick.isChecked()] + self.extra

    def destination(self):
        """The folder on the disk, or an empty text if it isn't connected."""
        return profile_store.disk_folder(self.mine.get("disk") or {}, self.disks)

    def save(self):
        """Writes the profile. The disk's place can differ each time that it's
        connected, so the jobs are made again whenever it's seen."""
        old = self.profiles.get(NAME) or profile_store.new_profile()
        self.mine["folders"] = [places.shorten(p) for p in self.folders()]
        self.mine["apps"] = self.apps.isChecked()
        target = self.destination() or self.mine.get("last_place", "")
        if target:
            self.mine["last_place"] = target
        jobs = [{"src": p, "dst": target} for p in self.folders()] if target else []
        if target and self.apps.isChecked():
            jobs.append({"src": places.HOME, "dst": target, "name": "Settings", "only_hidden": True,
                         "exclude": NOT_THESE})
        kind = self.time.currentData()
        self.profiles[NAME] = dict(
            old, jobs=jobs, simple=self.mine, sched_type=kind, sched_time="00:00", sched_day="Monday", catch_up=True,
            mode=MODE_INCREMENTAL, versioning=VERSION_KEEP, retention_days=30, workers=2)
        profile_store.save(self.profiles)

    def changed(self, *_):
        if self.loading:
            return
        self.save()
        auto.set_timer(any(p.get("sched_type", "Manual") != "Manual" and p.get("jobs")
                           for p in self.profiles.values()))
        self.refresh()

    def show_extra(self):
        while self.more.count():
            self.more.takeAt(0).widget().deleteLater()
        for path in self.extra:
            tick = QCheckBox(places.shorten(path), checked=True)
            tick.toggled.connect(lambda _on, p=path: self.drop(p))
            self.more.addWidget(tick)

    def drop(self, path):
        self.extra.remove(path)
        self.show_extra()
        self.changed()

    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Which folder?", places.HOME)
        if not path or path in self.folders():
            return
        if path in self.ticks:
            self.ticks[path].setChecked(True)
        elif path == places.HOME or places.HOME.startswith(path.rstrip("/") + "/"):
            QMessageBox.information(self, "Choose a smaller folder", "This folder holds more than your own files. "
                                    "Tick the folders that you want above.")
        else:
            self.extra = sorted(self.extra + [path])
            self.show_extra()
            self.changed()

    # --- where
    def look_for_disks(self):
        now = places.disks()
        if [d["uuid"] + d["folder"] for d in now] == [d["uuid"] + d["folder"] for d in self.disks] \
                and self.where.count():
            return
        self.disks = now
        if self.loading or self.worker is None:
            self.fill_where()
            if not self.loading:
                self.save()
                self.refresh()

    def fill_where(self):
        self.where.clear()
        disk = self.mine.get("disk") or {}
        current = -1
        if not disk:
            self.where.addItem("Choose a disk…", None)
            current = 0
        for d in self.disks:
            self.where.addItem(QIcon.fromTheme("drive-removable-media" if d["removable"] else "drive-harddisk"),
                               f"{d['name']}  ({human(d['free'])} free of {human(d['total'])})"
                               if d["folder"] else f"{d['name']}  ({human(d['total'])})", d)
            if disk.get("uuid") and d["uuid"] == disk["uuid"]:
                current = self.where.count() - 1
        if disk and current < 0:
            name = disk.get("name") or disk.get("folder")
            away = "" if disk.get("folder") and os.path.isdir(disk["folder"]) else "  (not connected)"
            self.where.addItem(name + away, "keep")
            current = self.where.count() - 1
        self.where.addItem("Another folder, or a folder on the network…", "folder")
        self.where.setCurrentIndex(current)

    def where_chosen(self, index):
        what = self.where.itemData(index)
        if what == "folder":
            path = QFileDialog.getExistingDirectory(self, "Where should the backup go?", "/")
            if path and not self.on_system_disk(path):
                self.mine["disk"] = {"folder": path, "name": path}
        elif isinstance(what, dict) and self.can_write(what):
            self.mine["disk"] = {"uuid": what["uuid"], "name": what["name"]} if what["uuid"] else \
                {"folder": os.path.join(what["folder"], "MilBack"), "name": what["name"]}
        self.fill_where()
        self.changed()

    def can_write(self, disk):
        if not disk["folder"]:
            if not places.open_disk(disk):
                QMessageBox.warning(self, "That didn't work", "This disk can't be opened. Try it in Files.")
                return False
            self.disks = places.disks()
            disk = next((d for d in self.disks if d["uuid"] == disk["uuid"]), disk)
        if disk.get("read_only"):
            QMessageBox.information(
                self, "This disk can only be read", "Nothing can be written to it. If it's from a Windows PC, shut Windows "
                "down completely (hold Shift while you choose Shut down), and connect the disk again.")
            return False
        if disk.get("writable", True):
            return True
        # A disk that was formatted by the system belongs to the system.
        if QMessageBox.question(self, "This disk isn't yours yet", "MilBack needs a folder on this disk. You have to give "
                                "your password to make it. Nothing else on the disk changes.") \
                != QMessageBox.StandardButton.Yes:
            return False
        made = subprocess.run(["pkexec", "install", "-d", "-o", str(os.getuid()), "-g", str(os.getgid()),
                               os.path.join(disk["folder"], "MilBack")], capture_output=True, text=True)
        if made.returncode and made.returncode != 126:
            QMessageBox.warning(self, "That didn't work", made.stderr.strip() or "The folder couldn't be made.")
        return made.returncode == 0

    def on_system_disk(self, path):
        if os.stat(path).st_dev not in (os.stat("/").st_dev, os.stat(places.HOME).st_dev):
            return False
        return QMessageBox.question(
            self, "That's the same disk", "This folder is on the disk that your files are on. If that disk breaks, "
            "the backup is gone too.\n\nUse it anyway?") != QMessageBox.StandardButton.Yes

    # --- what it says
    def refresh(self):
        busy = self.worker is not None
        record = load_status().get(NAME)
        done = profile_store.last_done(record)
        connected = bool(self.destination())
        chosen = bool(self.mine.get("disk"))
        self.choices.setEnabled(not busy)
        self.go.setVisible(not busy)
        self.back.setVisible(not busy)
        self.halt.setVisible(busy)
        self.bar.setVisible(busy)
        self.go.setEnabled(connected and bool(self.folders() or self.apps.isChecked()))
        kind = self.time.currentData()
        self.time_note.setText("" if kind == "Manual" else
                               "It starts by itself when the disk is connected. MilBack doesn't have to be open."
                               if auto.timer_exists() else "It starts by itself while MilBack is open.")
        self.time_note.setVisible(kind != "Manual")
        self.where_note.setText("" if connected else "Connect the disk, and it appears here." if not chosen else
                                "Connect this disk to start.")
        self.where_note.setVisible(not connected)
        if busy:
            return
        trouble = in_words(record)
        if done:
            self.state.setText(f"Last backup: {when(done)}")
            self.detail.setText(trouble or "Everything that you chose is in the backup.")
        else:
            self.state.setText("There's no backup yet")
            self.detail.setText(trouble or "Use an external disk. If this PC breaks or gets stolen, that disk has your "
                                           "files.")

    # --- doing it
    def start(self):
        self.lock = auto.lock()
        if self.lock is None:
            QMessageBox.information(self, "Already busy", "Another backup is running now. Try again in a moment.")
            return
        self.save()
        place = self.destination()
        try:
            os.makedirs(place, exist_ok=True)
        except OSError as e:
            self.lock.close()
            QMessageBox.warning(self, "That didn't work", f"MilBack can't write to this disk: {e.strerror}.")
            return
        self.worker = BackupWorker(profile_store.to_settings(self.profiles[NAME]), NAME)
        self.worker.scan_progress.connect(lambda seen, found, size, _f: self.detail.setText(
            f"{seen:,} files looked at, {found:,} to copy"))
        self.worker.scan_finished.connect(self.scanned)
        self.worker.chunk_finished.connect(self.copied)
        self.worker.finished.connect(self.finished)
        self.state.setText("Looking for what's new…")
        self.detail.setText(f"To {place}")
        self.bar.setRange(0, 0)
        self.refresh()
        self.worker.start()

    def scanned(self, files, size):
        self.total = int(size)
        self.since = time.time()
        self.state.setText(f"Copying {files:,} files…" if files else "Nothing new to copy")
        self.bar.setRange(0, 1000)

    def copied(self, done):
        if not self.total:
            return
        self.bar.setValue(int(done / self.total * 1000))
        text = f"{human(done)} of {human(self.total)}"
        gone = time.time() - self.since
        if gone > 20 and done:
            left = gone / done * (self.total - done)
            text += (", less than a minute to go" if left < 60 else f", about {round(left / 60)} minutes to go"
                     if left < 5400 else f", about {round(left / 3600)} hours to go")
        self.detail.setText(text)

    def stop(self):
        self.state.setText("Stopping…")
        self.worker.stop()

    def finished(self, *_):
        self.worker.wait(10000)
        self.worker = None
        self.lock.close()
        self.refresh()

    def restore(self):
        import restore_ui
        restore_ui.RestoreWindow(self).exec()

    def closeEvent(self, event):
        if self.worker is not None:
            answer = QMessageBox.question(self, "A backup is running", "Stop it? It continues where it was the next "
                                                                       "time.")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.worker.stop()
            self.worker.wait(30000)
        event.accept()
