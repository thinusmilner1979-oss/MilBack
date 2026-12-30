"""Putting files back: choose a backup, choose what, and where it goes."""
import os

from PyQt6.QtCore import QDir, QSortFilterProxyModel, Qt
from PyQt6.QtGui import QFileSystemModel
from PyQt6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
                             QMessageBox, QProgressBar, QPushButton, QRadioButton,
                             QTreeView, QVBoxLayout)

import look
import places
import restore
from engine import human


class Visible(QSortFilterProxyModel):
    """The backup without MilBack's own files."""
    def filterAcceptsRow(self, row, parent):
        name = self.sourceModel().index(row, 0, parent).data() or ""
        return not restore.hidden(name)


class RestoreWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Put files back")
        self.resize(720, 600)
        self.worker = None
        self.backup = self.manifest = None
        look.apply(self)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 20)
        box.setSpacing(10)
        box.addWidget(QLabel("Put files back from a backup", objectName="title"))

        self.which = QComboBox()
        self.which.activated.connect(self.chosen)
        box.addWidget(self.which)
        self.help = QLabel("Choose a file or a folder. Hold Ctrl to choose more than one.", objectName="soft",
                           wordWrap=True)
        box.addWidget(self.help)

        self.files = QFileSystemModel(self)
        self.files.setFilter(QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot | QDir.Filter.Hidden)
        self.files.setReadOnly(True)
        self.view = Visible(self)
        self.view.setSourceModel(self.files)
        self.tree = QTreeView(sortingEnabled=True, alternatingRowColors=False)
        self.tree.setModel(self.view)
        self.tree.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        self.tree.hideColumn(2)
        self.tree.setColumnWidth(0, 380)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.selectionModel().selectionChanged.connect(self.refresh)
        box.addWidget(self.tree, 1)

        self.version = QComboBox(visible=False)
        box.addWidget(self.version)
        box.addWidget(QLabel("If a file is still there:", objectName="heading"))
        self.keep = QRadioButton("Leave it as it is, and only put back what's missing", checked=True)
        self.replace = QRadioButton("Put the one from the backup in its place. The current one stays, with "
                                    "“before restoring” in its name")
        box.addWidget(self.keep)
        box.addWidget(self.replace)

        self.bar = QProgressBar(visible=False, textVisible=False)
        box.addWidget(self.bar)
        self.say = QLabel(objectName="soft", wordWrap=True)
        box.addWidget(self.say)
        row = QHBoxLayout()
        self.go = QPushButton("Put back", objectName="main")
        self.go.clicked.connect(lambda: self.start(None))
        self.other = QPushButton("Put in another folder…")
        self.other.clicked.connect(self.elsewhere)
        self.everything = QPushButton("Choose everything")
        self.everything.clicked.connect(self.choose_all)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        for b in (self.go, self.other, self.everything):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(close)
        box.addLayout(row)
        self.find()

    # --- which backup
    def find(self):
        self.which.clear()
        for disk, folder, data in places.backups():
            self.which.addItem(f"{data.get('computer') or 'Backup'}, on {disk['name']}", (folder, data))
        self.which.addItem("A backup in another folder…", None)
        self.which.setCurrentIndex(0)
        if self.which.count() > 1:
            self.show_backup(*self.which.itemData(0))
        else:
            self.help.setText("There's no backup on the disks that are connected now. Connect the disk and open this "
                              "window again, or choose the folder with the backup above.")
            self.refresh()

    def chosen(self, index):
        data = self.which.itemData(index)
        if data:
            self.show_backup(*data)
            return
        path = QFileDialog.getExistingDirectory(self, "Which folder has the backup?", "/")
        if path:
            self.show_backup(path, places.read_manifest(path))

    def show_backup(self, folder, manifest):
        self.backup, self.manifest = folder, manifest
        self.files.setRootPath(folder)
        self.tree.setRootIndex(self.view.mapFromSource(self.files.index(folder)))
        self.help.setText("Choose a file or a folder. Hold Ctrl to choose more than one."
                          if manifest else "MilBack doesn't know where these files came from, so choose “Put in another "
                                           "folder”.")
        self.refresh()

    # --- what
    def selected(self):
        paths = sorted({self.files.filePath(self.view.mapToSource(i))
                        for i in self.tree.selectionModel().selectedRows(0)})
        # A folder brings along what's in it.
        return [p for p in paths if not any(p.startswith(q + os.sep) for q in paths if q != p)]

    def choose_all(self):
        self.tree.collapseAll()
        self.tree.selectAll()

    def refresh(self, *_):
        paths = self.selected() if self.backup else []
        old = restore.versions(paths[0]) if len(paths) == 1 and os.path.isfile(paths[0]) else []
        self.version.setVisible(bool(old))
        self.version.clear()
        if old:
            self.version.addItem("The newest version", None)
            for day, path in old:
                self.version.addItem(f"An older version, replaced on {day}  ({human(os.path.getsize(path))})", path)
        ready = bool(paths) and self.worker is None
        self.go.setEnabled(ready and bool(self.manifest))
        self.other.setEnabled(ready)
        self.everything.setEnabled(bool(self.backup) and self.worker is None)

    def elsewhere(self):
        path = QFileDialog.getExistingDirectory(self, "Where should they go?", places.HOME)
        if path:
            self.start(path)

    def pairs(self, folder):
        out = []
        for path in self.selected():
            source = self.version.currentData() or path if self.version.isVisible() else path
            target = os.path.join(folder, os.path.basename(path)) if folder else \
                restore.home_of(path, self.backup, self.manifest)
            if target is not None:
                out.append((source, target))
        return out

    # --- doing it
    def start(self, folder):
        pairs = self.pairs(folder)
        if not pairs:
            QMessageBox.information(self, "Choose another folder", "MilBack doesn't know where this came from. Use “Put "
                                                                   "in another folder”.")
            return
        self.worker = restore.RestoreWorker(pairs, restore.REPLACE if self.replace.isChecked() else restore.KEEP_CURRENT)
        self.worker.progress.connect(self.progress)
        self.worker.done.connect(self.finished)
        self.bar.setVisible(True)
        self.bar.setRange(0, 0)
        self.tree.setEnabled(False)
        self.refresh()
        self.worker.start()

    def progress(self, what, done, total):
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        self.say.setText(f"{what}  ({done:,} of {total:,})" if total else what)

    def finished(self, r):
        self.worker.wait(10000)
        self.worker = None
        self.bar.setVisible(False)
        self.tree.setEnabled(True)
        words = [f"{r['restored']:,} file{'s' if r['restored'] != 1 else ''} put back."]
        if r["same"]:
            words.append(f"{r['same']:,} were still there and the same.")
        if r["kept"]:
            words.append(f"{r['kept']:,} were there but different, and left as they are.")
        if r["renamed"]:
            words.append(f"{r['renamed']:,} files got “before restoring” in their name.")
        if r["errors"]:
            words.append(f"{len(r['errors']):,} didn't work: " + "; ".join(r["errors"][:3]))
        self.say.setText(" ".join(words))
        self.refresh()

    def closeEvent(self, event):
        if self.worker is not None:
            self.worker.stop()
            self.worker.wait(30000)
        event.accept()
