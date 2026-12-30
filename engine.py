import errno
import fnmatch
import hashlib
import json
import os
import queue
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QThread, pyqtSignal

from index import StateIndex, job_key
from runlog import RunLog
import places

# Retrying these just burns the retry budget: the read will never succeed.
NON_RETRYABLE = (errno.EACCES, errno.EPERM, errno.EIO, errno.ENOENT, errno.EISDIR)

PART_SUFFIX = ".milback-part"
VERSIONS_DIR = ".milback-versions"
SNAPSHOT_DIR = ".milback-snapshots"

MODE_INCREMENTAL = "Add & Update (Incremental)"
MODE_MIRROR = "Exact Sync (Mirror)"
MODE_OVERWRITE = "Full Overwrite"

VERSION_NONE = "Overwrite in place"
VERSION_KEEP = "Keep previous versions"
VERSION_SNAPSHOT = "Hardlink snapshots"


def target_roots(jobs):
    """Where each job's copy goes: a folder with the source's name.

    Two sources can have the same name (/one/Photos and /two/Photos). Sharing a
    folder would mix them up, and a mirror would delete one of the two. The
    first keeps the plain name, so existing backups stay where they are; the
    next ones get the name of the folder that they're in added to it. A job can
    also say what its folder is called."""
    taken, out = set(), []
    for job in jobs:
        src = os.path.abspath(job["src"].rstrip(os.sep) or os.sep)
        base = os.path.abspath(job["dst"])
        name = job.get("name") or os.path.basename(src) or "root"
        parent = os.path.basename(os.path.dirname(src)) or "root"
        choice, n = os.path.join(base, name), 2
        while choice in taken:
            label = parent if n == 2 else f"{parent} {n - 1}"
            choice = os.path.join(base, f"{name} ({label})")
            n += 1
        taken.add(choice)
        out.append(choice)
    return out


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def duration(seconds):
    seconds = int(max(seconds, 0))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


def file_digest(path, full=True, chunk=1024 * 1024):
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(path, "rb") as f:
            if full:
                for block in iter(lambda: f.read(chunk), b""):
                    h.update(block)
            else:
                h.update(f.read(chunk))
                f.seek(0, os.SEEK_END)
                size = f.tell()
                if size > chunk:
                    f.seek(size - chunk)
                    h.update(f.read(chunk))
        return h.hexdigest()
    except OSError:
        return None


class _Counters:
    def __init__(self):
        self.lock = threading.Lock()
        self.bytes_done = 0
        self.files_done = 0
        self.files_found = 0
        self.bytes_found = 0
        self.failed = 0
        self.in_use = 0
        self.skipped = 0
        self.entries_seen = 0


class BackupWorker(QThread):
    progress_update = pyqtSignal(str)
    error_found = pyqtSignal(str)
    task_stats_ready = pyqtSignal(int, object)
    chunk_finished = pyqtSignal(object)
    scan_progress = pyqtSignal(int, int, object, str)
    scan_finished = pyqtSignal(int, object)
    # Shadows QThread.finished on purpose; main.py connects to this one.
    finished = pyqtSignal(int, int, int)

    SCAN_REPORT_EVERY = 2000
    MAX_ERRORS_SHOWN = 50
    UI_HZ = 10

    def __init__(self, settings, profile_name="backup"):
        super().__init__()
        s = settings
        self.profile_name = profile_name
        self.jobs = s.get("jobs", [])
        self.backup_mode = s.get("backup_mode", s.get("mode", MODE_INCREMENTAL))
        self.deep_verify = s.get("deep_verify", s.get("deep", False))
        self.quick_verify = s.get("quick_verify", False)
        self.retries = s.get("retries", 5)
        self.follow_links = s.get("follow_links", True)
        self.mtime_tolerance = s.get("mtime_tolerance", 2)
        self.workers = max(1, int(s.get("workers", 4)))
        self.dry_run = s.get("dry_run", False)
        self.versioning = s.get("versioning", VERSION_NONE)
        self.retention_days = int(s.get("retention_days", 30))
        self.trust_index = s.get("trust_index", False)
        self.verify_interval_days = int(s.get("verify_interval_days", 7))
        self.max_delete_ratio = float(s.get("max_delete_ratio", 0.20))
        self.allow_large_deletes = s.get("allow_large_deletes", False)
        self.buffer_size = int(s.get("buffer_size", 1024 * 1024))
        self.exclude = list(s.get("exclude", []))

        self.is_running = True
        self.c = _Counters()
        self.scan_errors = []
        self.copy_errors = []
        self._errors_emitted = 0
        self._last_chatter = 0.0
        self._last_tick = 0.0
        self._emit_lock = threading.Lock()
        self._index = None
        self._log = None
        self._queue = queue.Queue(maxsize=2000)
        self._plan = []
        self._scanning = True
        self._index_writes = []
        self._deleted = 0
        self._scan_seconds = 0.0
        self._no_utime = False
        self._no_fsync = False
        self._roots = []
        self._growth = 0
        self._unreachable = False
        self.reasons = {}
        self.reason_bytes = {}

    def stop(self):
        self.is_running = False

    def _say(self, message):
        if self._log:
            self._log.write(message)
        self.progress_update.emit(message)

    def _chatter(self, message):
        # Per-file noise only. Anything a user might need to act on goes through
        # _say, because throttling can drop a message that is only sent once.
        if self._log:
            self._log.write(message)
        now = time.time()
        if (now - self._last_chatter) > (1.0 / self.UI_HZ):
            self._last_chatter = now
            self.progress_update.emit(message)

    def _fail(self, message, bucket):
        bucket.append(message)
        if self._log:
            self._log.write("ERROR " + message)
        with self._emit_lock:
            if self._errors_emitted < self.MAX_ERRORS_SHOWN:
                self._errors_emitted += 1
                self.error_found.emit(message)
            elif self._errors_emitted == self.MAX_ERRORS_SHOWN:
                self._errors_emitted += 1
                self.error_found.emit(
                    "... further errors suppressed; the run log has them all.")

    def run(self):
        self._log = RunLog(self.profile_name)
        self._index = StateIndex()
        started = time.time()
        label = "DRY RUN" if self.dry_run else "BACKUP"
        self._say(f"--- {label}: {self.profile_name} ---")

        if not self.jobs:
            self._fail("This profile has no jobs. Nothing to back up.", self.scan_errors)
            self._finish(started)
            return

        self._roots = target_roots(self.jobs)
        plans = []
        for job, root in zip(self.jobs, self._roots):
            if not self.is_running:
                break
            plan = self._scan_job(job, root)
            if plan:
                plans.append(plan)

        self._scanning = False
        self._scan_seconds = time.time() - started
        self._say(f"--- SCANNED in {duration(self._scan_seconds)}: "
                  f"{self.c.entries_seen:,} files examined, "
                  f"{self.c.files_found:,} to copy ({human(self.c.bytes_found)}) ---")
        self.scan_finished.emit(self.c.files_found, self.c.bytes_found)

        if self.is_running and self._plan and not self.dry_run and not self._has_room():
            self._plan = []
            plans = []
            self._unreachable = True

        if self.is_running and self._plan:
            pool = ThreadPoolExecutor(max_workers=self.workers)
            futures = [pool.submit(self._copy_worker) for _ in range(self.workers)]
            try:
                for task in self._plan:
                    if not self.is_running:
                        break
                    self._queue.put(task)
            finally:
                for _ in futures:
                    self._queue.put(None)
                pool.shutdown(wait=True)
        self._plan = []

        for plan in plans:
            if not self.is_running:
                break
            self._finish_job(plan)

        if self._index_writes:
            self._index.record_many(self._index_writes)
            self._index.commit()
            self._index_writes = []

        if plans and not self.dry_run:
            self._write_manifests()

        self._finish(started)

    def _has_room(self):
        """Checked before the first copy: a disk that fills up halfway leaves a
        backup that looks finished and isn't."""
        for base in {os.path.abspath(j["dst"]) for j in self.jobs if os.path.isdir(j["dst"])}:
            device = os.stat(base).st_dev
            need = sum(t["growth"] for t in self._plan if t["device"] == device)
            free = shutil.disk_usage(base).free
            if need > free:
                self._fail(f"NOT ENOUGH ROOM: this needs {human(need)}, and there is "
                           f"{human(free)} free on {base}. Nothing was copied.",
                           self.scan_errors)
                return False
        return True

    def _write_manifests(self):
        """Leaves a note next to the backup of where everything came from, so
        that it can be put back on another PC, or after a new installation."""
        for base in {os.path.abspath(j["dst"]) for j in self.jobs if os.path.isdir(j["dst"])}:
            entries = [{"from": places.shorten(os.path.abspath(j["src"])),
                        "folder": os.path.relpath(root, base)}
                       for j, root in zip(self.jobs, self._roots)
                       if os.path.abspath(j["dst"]) == base]
            path = os.path.join(base, places.MANIFEST)
            try:
                known = places.read_manifest(base)
                kept = [e for e in known.get("folders", [])
                        if e.get("folder") not in {x["folder"] for x in entries}]
                with open(path + ".tmp", "w", encoding="utf-8") as f:
                    json.dump({"program": "MilBack", "computer": os.uname().nodename,
                               "finished": time.time(), "folders": kept + entries}, f, indent=2)
                os.replace(path + ".tmp", path)
            except OSError as e:
                self._say(f"Could not write {path}: {e.strerror}")

    def _finish(self, started):
        c = self.c
        elapsed = max(time.time() - started, 0.001)
        summary = {
            "mode": self.backup_mode,
            "dry_run": self.dry_run,
            "files_found": c.files_found,
            "files_copied": c.files_done,
            "files_skipped": c.skipped,
            "files_failed": c.failed,
            "files_in_use": c.in_use,
            "files_deleted": self._deleted,
            "bytes_copied": c.bytes_done,
            "scan_seconds": round(self._scan_seconds, 1),
            "scan_errors": len(self.scan_errors),
            "copy_errors": len(self.copy_errors),
            "stopped_early": not self.is_running,
            "problems": (self.scan_errors + self.copy_errors)[:5],
            # Whether this counts as "the backup of today". Not if a disk was
            # missing or full: then it has to run again once that's solved.
            "completed": self.is_running and not self._unreachable and bool(self.jobs)
                         and not self.dry_run,
        }
        for category, count in sorted(self.reasons.items(), key=lambda kv: -kv[1]):
            self._say(f"---   {count:,} files {category} "
                      f"({human(self.reason_bytes.get(category, 0))})")
        if self.dry_run:
            head = (f"--- DRY RUN: {c.files_done:,} would be copied "
                    f"({human(c.bytes_done)})")
        else:
            head = (f"--- DONE: {c.files_done:,} copied "
                    f"({human(c.bytes_done)} at {human(c.bytes_done / elapsed)}/s)")
        self._say(f"{head}, {c.skipped:,} unchanged, {c.failed:,} failed, "
                  f"{self._deleted:,} removed, {len(self.scan_errors):,} scan errors ---")
        if self._log:
            self._log.close(summary)
        if self._index:
            self._index.close()
        self.finished.emit(c.files_found, c.files_done, c.in_use)

    def _scan_job(self, job, target_root):
        src = os.path.abspath(job["src"].rstrip(os.sep))
        dst_base = os.path.abspath(job["dst"])
        key = job_key(src, dst_base)

        errors_before = len(self.scan_errors)

        if not os.path.isdir(src):
            self._fail(f"SOURCE MISSING: {src}", self.scan_errors)
            self._unreachable = True
            return None
        if not os.path.isdir(dst_base):
            self._fail(f"DESTINATION MISSING: {dst_base}", self.scan_errors)
            self._unreachable = True
            return None

        known = self._index.load_job(key) if self.trust_index else {}
        due = (time.time() - self._index.last_verify(key)) > (
            self.verify_interval_days * 86400)
        if known and due:
            self._say("Index is due for verification; checking the destination.")
            known = {}

        self._say(f"Scanning: {src}")
        seen = set()
        structure = set() if self.backup_mode == MODE_MIRROR else None
        self._walk(src, target_root, dst_base, key, known, seen, structure,
                   self.exclude + list(job.get("exclude", [])), job.get("only_hidden", False))

        return {
            "src": src, "target_root": target_root, "key": key,
            "known": bool(known), "seen": seen, "structure": structure,
            # Captured now, not at cleanup time: by then later jobs have added
            # their own scan errors, which say nothing about this job.
            "scan_failed": len(self.scan_errors) > errors_before,
        }

    def _finish_job(self, plan):
        key = plan["key"]
        if self.trust_index:
            self._index.prune_missing(key, plan["seen"])
        if plan["known"] or self.trust_index:
            self._index.mark_verified(key)

        if self.backup_mode == MODE_MIRROR:
            self._mirror_cleanup(plan["src"], plan["target_root"], plan["structure"],
                                 len(plan["seen"]), plan["scan_failed"])

        if self.versioning != VERSION_NONE and not self.dry_run:
            self.prune_versions(plan["target_root"])

    def _listdir(self, path):
        delay = 1
        for attempt in range(self.retries + 1):
            if not self.is_running:
                return None
            try:
                with os.scandir(path) as it:
                    return list(it)
            except OSError as e:
                if e.errno in (errno.EACCES, errno.EPERM, errno.ENOENT, errno.ENOTDIR):
                    self._fail(f"FOLDER SKIPPED: {path} - {e.strerror}", self.scan_errors)
                    return None
                if attempt < self.retries:
                    self._say(f"Folder unreadable ({e.strerror}), retry "
                              f"{attempt + 1}/{self.retries}: {path}")
                    time.sleep(delay)
                    delay = min(delay * 2, 30)
                else:
                    self._fail(f"FOLDER FAILED after {self.retries} retries: "
                               f"{path} - {e.strerror}", self.scan_errors)
                    return None
        return None

    def _dest_listing(self, path):
        # One directory listing instead of a stat per file. On a share that is
        # one round trip for the whole folder rather than one for each entry.
        try:
            with os.scandir(path) as it:
                out = {}
                for e in it:
                    try:
                        st = e.stat()
                        out[e.name] = (st.st_size, st.st_mtime)
                    except OSError:
                        pass
                return out
        except FileNotFoundError:
            return {}
        except OSError as e:
            # An unreadable folder is not an empty one. Saying nothing here
            # would queue every file in it as new.
            self._fail(f"DESTINATION FOLDER UNREADABLE, its files will all look "
                       f"new: {path} - {e.strerror}", self.scan_errors)
            return {}

    def _walk(self, src_root, dst_root, dst_base, key, known, seen, structure,
              exclude=(), only_hidden=False):
        visited = set()
        stack = [(src_root, dst_root)]
        # Links to folders wait until every real folder has been done. A folder
        # is only copied once, and it should be found under its own name.
        links = []
        device = os.stat(dst_base).st_dev
        forbidden = [os.path.realpath(p).rstrip(os.sep) for p in (dst_base, dst_root) if p]

        while (stack or links) and self.is_running:
            if stack:
                current_src, current_dst = stack.pop()
            else:
                current_src, current_dst = links.pop(0)
                if self._contains(current_src, src_root):
                    # Wine has one of these: "drive Z:" is the whole disk.
                    self._say(f"Not following a link to a folder that contains the "
                              f"source: {current_src}")
                    continue

            here = os.path.realpath(current_src).rstrip(os.sep)
            if any(here == f or here.startswith(f + os.sep) for f in forbidden):
                self._say(f"Not descending into the destination: {current_src}")
                continue

            try:
                st = os.stat(current_src)
                ident = (st.st_dev, st.st_ino)
                if ident in visited:
                    self._say(f"Symlink loop skipped: {current_src}")
                    continue
                visited.add(ident)
            except OSError as e:
                self._fail(f"FOLDER SKIPPED: {current_src} - {e.strerror}", self.scan_errors)
                continue

            entries = self._listdir(current_src)
            if entries is None:
                continue

            dest_files = None
            for entry in entries:
                if not self.is_running:
                    return
                self.c.entries_seen += 1
                if self.c.entries_seen % self.SCAN_REPORT_EVERY == 0:
                    self._chatter(f"Scanning... {self.c.entries_seen:,} examined, "
                                  f"{self.c.files_found:,} queued")
                    self.scan_progress.emit(self.c.entries_seen, self.c.files_found,
                                            self.c.bytes_found, current_src)

                target_path = os.path.join(current_dst, entry.name)
                try:
                    if entry.is_symlink() and not self.follow_links:
                        continue
                    if exclude and self._excluded(entry, src_root, exclude):
                        continue
                    if only_hidden and current_src == src_root and not entry.name.startswith("."):
                        continue
                    if structure is not None:
                        structure.add(target_path)
                    if entry.is_dir():
                        (links if entry.is_symlink() else stack).append(
                            (entry.path, target_path))
                        continue
                    if not entry.is_file():
                        continue

                    st = entry.stat()
                    seen.add(entry.path)

                    if self._unchanged(entry.path, st, known):
                        self.c.skipped += 1
                        continue

                    if dest_files is None:
                        dest_files = self._dest_listing(current_dst)

                    verdict = self._needs_copy(st, dest_files.get(entry.name),
                                               entry.path, target_path)
                    if verdict:
                        category, detail = verdict
                        with self.c.lock:
                            self.c.files_found += 1
                            self.c.bytes_found += st.st_size
                            self.reasons[category] = self.reasons.get(category, 0) + 1
                            self.reason_bytes[category] = (
                                self.reason_bytes.get(category, 0) + st.st_size)
                        old = dest_files.get(entry.name)
                        self._plan.append({
                            "device": device,
                            "growth": st.st_size - (
                                old[0] if old and self.versioning == VERSION_NONE else 0),
                            "src": entry.path, "dst": target_path, "why": detail,
                            "size": st.st_size, "mtime": st.st_mtime, "job": key,
                        })
                        verb = "would copy" if self.dry_run else "queued"
                        self._chatter(f"{verb} [{detail}]: {entry.path}")
                    else:
                        self.c.skipped += 1
                        self._index_writes.append(
                            (key, entry.path, target_path, st.st_size, st.st_mtime, None))
                except OSError as e:
                    self._fail(f"SKIPPED: {entry.path} - {e.strerror}", self.scan_errors)

    @staticmethod
    def _contains(folder, inner):
        outer = os.path.realpath(folder).rstrip(os.sep) + os.sep
        return (os.path.realpath(inner).rstrip(os.sep) + os.sep).startswith(outer)

    @staticmethod
    def _excluded(entry, src_root, exclude):
        """A pattern with a slash is a path from the source folder. One without
        is a name, anywhere."""
        path = os.path.relpath(entry.path, src_root)
        for pattern in exclude:
            if fnmatch.fnmatchcase(path if "/" in pattern else entry.name,
                                   pattern.lstrip("/")):
                return True
        return False

    def _unchanged(self, src, st, known):
        record = known.get(src)
        if not record:
            return False
        size, mtime, _ = record
        return size == st.st_size and abs(mtime - st.st_mtime) <= self.mtime_tolerance

    def _needs_copy(self, st, dest_entry, src_path, dst_path):
        """Returns (category, detail) explaining the copy, or None to skip."""
        if self.backup_mode == MODE_OVERWRITE:
            return ("full overwrite", "full overwrite")
        if dest_entry is None:
            return ("not in backup", "not in backup")
        size, mtime = dest_entry
        if size != st.st_size:
            return ("different size", f"size {size:,} -> {st.st_size:,}")
        drift = st.st_mtime - mtime
        if abs(drift) > self.mtime_tolerance:
            hours = abs(drift) / 3600
            return ("different timestamp",
                    f"source is {hours:,.1f}h {'newer' if drift > 0 else 'older'}")
        if self.deep_verify:
            full = not self.quick_verify
            if file_digest(src_path, full) != file_digest(dst_path, full):
                return ("contents differ", "contents differ")
        return None

    def _copy_worker(self):
        while True:
            task = self._queue.get()
            if task is None:
                self._queue.task_done()
                return
            try:
                if not self.is_running:
                    continue
                if self.dry_run:
                    with self.c.lock:
                        self.c.files_done += 1
                        self.c.bytes_done += task["size"]
                    continue
                if self._copy(task["src"], task["dst"], task["size"]):
                    with self.c.lock:
                        self.c.files_done += 1
                    self._index_writes.append(
                        (task["job"], task["src"], task["dst"],
                         task["size"], task["mtime"], None))
                else:
                    with self.c.lock:
                        self.c.failed += 1
            finally:
                self._queue.task_done()

    def _copy(self, src, dst, expected):
        part = dst + PART_SUFFIX
        written = 0
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
        except OSError as e:
            self._fail(f"Cannot create folder for {dst} - {e.strerror}", self.copy_errors)
            return False

        resume_from = 0
        try:
            # A partial transfer from an interrupted run is resumed rather than
            # restarted, which matters when a single file takes minutes. Only if
            # the source has not changed since, or the two halves would not match.
            if os.path.exists(part):
                got = os.path.getsize(part)
                if 0 < got < expected and os.path.getmtime(src) <= os.path.getmtime(part):
                    resume_from = got
                else:
                    self._cleanup_part(part)
        except OSError:
            resume_from = 0

        try:
            self._make_version(dst)
            mode = "r+b" if resume_from else "wb"
            with open(src, "rb") as f_in, open(part, mode) as f_out:
                if resume_from:
                    f_in.seek(resume_from)
                    f_out.seek(resume_from)
                    written = resume_from
                while self.is_running:
                    chunk = None
                    delay = 1
                    for attempt in range(self.retries + 1):
                        if not self.is_running:
                            break
                        try:
                            chunk = f_in.read(self.buffer_size)
                            break
                        except OSError as e:
                            if e.errno in (errno.EBUSY, errno.ETXTBSY):
                                with self.c.lock:
                                    self.c.in_use += 1
                                self._fail(f"In use, skipped: {src}", self.copy_errors)
                                return False
                            if e.errno in NON_RETRYABLE:
                                self._fail(f"Unreadable ({e.strerror}), skipped: {src}",
                                           self.copy_errors)
                                return False
                            if attempt < self.retries:
                                time.sleep(delay)
                                delay = min(delay * 2, 30)
                            else:
                                self._fail(f"Unreadable, skipped: {src}", self.copy_errors)
                                return False
                    if not chunk:
                        break
                    f_out.write(chunk)
                    written += len(chunk)
                    with self.c.lock:
                        self.c.bytes_done += len(chunk)
                    self._tick(len(chunk))
                f_out.flush()
                try:
                    os.fsync(f_out.fileno())
                except OSError as e:
                    if not self._no_fsync:
                        self._no_fsync = True
                        self._say(f"Destination does not support fsync ({e.strerror}); "
                                  f"copies are written but not forced to disk.")

            if not self.is_running:
                return False
            if written != expected:
                self._fail(f"Short copy ({written:,} of {expected:,}): {src}",
                           self.copy_errors)
                return False

            st = os.stat(src)
            try:
                os.utime(part, (st.st_atime, st.st_mtime))
            except OSError as e:
                if not self._no_utime:
                    self._no_utime = True
                    self._say(f"Destination will not accept file timestamps "
                              f"({e.strerror}). Copies are correct, but every run "
                              f"will see them as changed and copy them again.")
            try:
                os.chmod(part, st.st_mode & 0o7777)
            except OSError:
                pass
            os.replace(part, dst)
            self._chatter(f"copied: {os.path.basename(src)}")
            return True
        except Exception as e:
            self._cleanup_part(part)
            self._fail(f"Error copying {os.path.basename(src)}: {e}", self.copy_errors)
            return False

    def _tick(self, n):
        now = time.time()
        # Its own clock. Sharing one with the per-file lines let the byte
        # updates, which fire far more often, starve them out of the log.
        if (now - self._last_tick) > (1.0 / self.UI_HZ):
            self._last_tick = now
            self.chunk_finished.emit(self.c.bytes_done)
            self.task_stats_ready.emit(self.c.files_found, self.c.bytes_found)

    @staticmethod
    def _cleanup_part(part):
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass

    def _version_root(self, dst):
        parts = os.path.abspath(dst).split(os.sep)
        for marker in (VERSIONS_DIR, SNAPSHOT_DIR):
            if marker in parts:
                return None
        return os.path.join(os.path.dirname(dst), VERSIONS_DIR,
                            time.strftime("%Y-%m-%d"))

    def _make_version(self, dst):
        if self.versioning == VERSION_NONE or self.dry_run:
            return
        if not os.path.exists(dst):
            return
        root = self._version_root(dst)
        if root is None:
            return
        try:
            os.makedirs(root, exist_ok=True)
            keep = os.path.join(root, os.path.basename(dst))
            if not os.path.exists(keep):
                if self.versioning == VERSION_SNAPSHOT:
                    try:
                        os.link(dst, keep)
                        return
                    except OSError:
                        pass
                shutil.copy2(dst, keep)
        except OSError as e:
            self._fail(f"Could not keep a previous version of {dst}: {e}",
                       self.copy_errors)

    def prune_versions(self, dst_base):
        if self.retention_days <= 0:
            return
        cutoff = time.time() - self.retention_days * 86400
        for root, dirs, _ in os.walk(dst_base):
            if os.path.basename(root) != VERSIONS_DIR:
                continue
            for day in dirs:
                path = os.path.join(root, day)
                try:
                    if os.path.getmtime(path) < cutoff:
                        shutil.rmtree(path, ignore_errors=True)
                except OSError:
                    pass

    def _mirror_cleanup(self, src, target_root, structure, source_count, scan_failed):
        if scan_failed:
            self._say("--- CLEANUP SKIPPED: the scan reported errors, so the source "
                      "listing is incomplete. ---")
            return
        if self.c.failed:
            self._say("--- CLEANUP SKIPPED: some files failed to copy. ---")
            return
        # An unmounted share reads as an empty directory, not as an error. Without
        # this the mirror would treat the whole backup as surplus and delete it.
        if source_count == 0:
            self._fail(
                f"CLEANUP REFUSED: {src} scanned as empty. If the share was not "
                f"mounted, deleting the destination would destroy the backup.",
                self.scan_errors)
            return
        if not os.path.isdir(target_root):
            return

        # Another job may keep its copy inside this folder.
        others = [r for r in self._roots
                  if r != target_root and r.startswith(target_root + os.sep)]

        def belongs_to_another(path):
            return any(path == r or path.startswith(r + os.sep)
                       or r.startswith(path + os.sep) for r in others)

        doomed = []
        doomed_files = 0
        existing = 0
        for root, dirs, files in os.walk(target_root, topdown=False):
            if VERSIONS_DIR in root.split(os.sep) or SNAPSHOT_DIR in root.split(os.sep):
                continue
            for name in files + dirs:
                if name in (VERSIONS_DIR, SNAPSHOT_DIR) or name.endswith(PART_SUFFIX):
                    continue
                path = os.path.join(root, name)
                if others and belongs_to_another(path):
                    continue
                is_file = os.path.isfile(path)
                if is_file:
                    existing += 1
                if path not in structure:
                    doomed.append(path)
                    if is_file:
                        doomed_files += 1

        ratio = (doomed_files / existing) if existing else 0
        if doomed_files and ratio > self.max_delete_ratio and not self.allow_large_deletes:
            self._fail(
                f"CLEANUP REFUSED: {doomed_files:,} of {existing:,} destination files "
                f"({ratio:.0%}) are not in the source, above the {self.max_delete_ratio:.0%} "
                f"limit. Nothing was deleted. Enable large deletions to override.",
                self.scan_errors)
            return

        if self.dry_run:
            self._say(f"--- DRY RUN: would remove {len(doomed):,} items ---")
            self._deleted = len(doomed)
            return

        for path in doomed:
            if not self.is_running:
                break
            try:
                if self.versioning != VERSION_NONE and os.path.isfile(path):
                    self._make_version(path)
                if os.path.isfile(path):
                    os.remove(path)
                    self._deleted += 1
                elif os.path.isdir(path):
                    os.rmdir(path)
                    self._deleted += 1
            except OSError:
                pass
        self._say(f"--- CLEANUP: removed {self._deleted:,} items ---")
