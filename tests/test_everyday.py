"""What goes wrong in daily life: disks that aren't there, folders with the same
name, links to everywhere, and putting files back."""
import json
import os
import tempfile
import unittest

# Before anything of MilBack is loaded: never the profiles, runs or logs of
# whoever runs these tests.
_OWN = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_OWN.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_OWN.name, "data")

import test_engine  # noqa: E402
from test_engine import EngineCase, tree, write  # noqa: F401

import places
import profiles
import restore
import runlog
from engine import MODE_MIRROR, VERSION_KEEP, target_roots


class Everyday(EngineCase):
    def run_jobs(self, jobs, **settings):
        loop = test_engine.QEventLoop()
        worker = test_engine.BackupWorker({"jobs": jobs, **settings}, "p")
        worker.finished.connect(lambda *a: loop.quit())
        worker.start()
        loop.exec()
        worker.wait(10000)
        return worker, runlog.load_status()["p"]

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def job(self, src=None):
        return {"src": src or self.src, "dst": self.dst}

    def test_link_to_whole_disk_is_not_followed(self):
        home = self.path("disk", "home")
        write(os.path.join(home, "Documents", "a.txt"))
        write(self.path("disk", "etc", "passwd"))
        os.makedirs(os.path.join(home, ".wine", "dosdevices"))
        os.symlink(self.path("disk"), os.path.join(home, ".wine", "dosdevices", "z:"))
        self.run_jobs([self.job(home)])
        self.assertEqual(list(tree(os.path.join(self.dst, "home"))), ["Documents/a.txt"])

    def test_link_to_another_disk_still_is(self):
        write(self.path("elsewhere", "film.mkv"))
        os.symlink(self.path("elsewhere"), os.path.join(self.src, "Films"))
        self.run_jobs([self.job()])
        self.assertIn("Films/film.mkv", tree(os.path.join(self.dst, "Data")))

    def test_link_to_the_backup_is_not_followed(self):
        write(os.path.join(self.src, "a"))
        os.symlink(self.dst, os.path.join(self.src, "my disk"))
        self.run_jobs([self.job()])
        self.run_jobs([self.job()])
        self.assertEqual(list(tree(os.path.join(self.dst, "Data"))), ["a"])

    def test_real_folder_wins_from_a_link_to_it(self):
        write(os.path.join(self.src, "Documents", "a.txt"))
        for n in range(6):
            os.makedirs(os.path.join(self.src, f"x{n}"))
            os.symlink(os.path.join(self.src, "Documents"), os.path.join(self.src, f"x{n}", "Docs"))
        self.run_jobs([self.job()])
        self.assertEqual(list(tree(os.path.join(self.dst, "Data"))), ["Documents/a.txt"])

    def test_missing_disk_does_not_count_as_a_backup(self):
        write(os.path.join(self.src, "a"))
        profile = dict(profiles.DEFAULTS, jobs=[self.job()], sched_type="Daily", sched_time="00:00")
        os.rmdir(self.dst)
        self.assertFalse(profiles.reachable(profile))
        _, record = self.run_jobs([self.job()])
        self.assertTrue(profiles.is_due(profile, profiles.last_done(record)))
        os.makedirs(self.dst)
        _, record = self.run_jobs([self.job()])
        self.assertFalse(profiles.is_due(profile, profiles.last_done(record)))
        good = record["last_completed"]
        os.rename(self.dst, self.dst + "-away")
        _, record = self.run_jobs([self.job()])
        self.assertEqual(profiles.last_done(record), good)

    def test_an_unreadable_file_does_count(self):
        write(os.path.join(self.src, "a"))
        os.symlink("/nowhere", os.path.join(self.src, "broken"))
        _, record = self.run_jobs([self.job()])
        self.assertTrue(record["completed"])

    def test_record_of_an_older_milback_is_understood(self):
        self.assertEqual(profiles.last_done({"finished": 5}), 5)
        self.assertEqual(profiles.last_done({"finished": 5, "dry_run": True}), 0)
        self.assertEqual(profiles.last_done(None), 0)

    def test_same_name_twice(self):
        for i in range(20):
            write(self.path("one", "Photos", f"{i}.jpg"), b"first")
        write(self.path("two", "Photos", "1.jpg"), b"second")
        write(self.path("two", "Photos", "only.jpg"), b"second")
        jobs = [self.job(self.path("one", "Photos")), self.job(self.path("two", "Photos"))]
        for _ in range(2):
            self.run_jobs(jobs, backup_mode=MODE_MIRROR)
        self.assertEqual(len(tree(os.path.join(self.dst, "Photos"))), 20)
        self.assertEqual(sorted(tree(os.path.join(self.dst, "Photos (two)"))), ["1.jpg", "only.jpg"])
        self.assertEqual(open(os.path.join(self.dst, "Photos", "1.jpg")).read(), "first")

    def test_names_stay_unique(self):
        jobs = [{"src": f"/{x}/a/P", "dst": "/d"} for x in "123"]
        self.assertEqual(target_roots(jobs), ["/d/P", "/d/P (a)", "/d/P (a 2)"])

    def test_mirror_leaves_a_job_inside_it_alone(self):
        for i in range(20):
            write(os.path.join(self.src, str(i)))
        inner = write(self.path("other", "Inner", "x"))
        os.makedirs(os.path.join(self.dst, "Data"))
        jobs = [self.job(), {"src": os.path.dirname(inner), "dst": os.path.join(self.dst, "Data")}]
        for _ in range(2):
            self.run_jobs(jobs, backup_mode=MODE_MIRROR)
        self.assertIn("Inner/x", tree(os.path.join(self.dst, "Data")))

    def test_exclude(self):
        for name in (".cache/x", "a/.cache/x", "Documents/a", "Documents/b.tmp",
                     ".local/share/Trash/files/x", "keep/.local/share/Trash/x"):
            write(os.path.join(self.src, name))
        self.run_jobs([self.job()], exclude=[".cache", "*.tmp", ".local/share/Trash"])
        self.assertEqual(sorted(tree(os.path.join(self.dst, "Data"))),
                         ["Documents/a", "keep/.local/share/Trash/x"])

    def test_full_disk_copies_nothing(self):
        write(os.path.join(self.src, "a"))
        import engine
        real = engine.shutil.disk_usage
        engine.shutil.disk_usage = lambda p: real(p)._replace(free=10)
        try:
            worker, record = self.run_jobs([self.job()])
        finally:
            engine.shutil.disk_usage = real
        self.assertEqual(tree(self.dst), {})
        self.assertFalse(record["completed"])
        self.assertIn("NOT ENOUGH ROOM", worker.scan_errors[0])

    def test_closing_the_full_window_leaves_the_timer_on(self):
        # Upgraded from an older version: a schedule, and no timer yet.
        import main
        profiles.save({"p": dict(profiles.DEFAULTS, jobs=[self.job()], sched_type="Daily")})
        asked, real = [], (main.auto.timer_exists, main.auto.set_timer)
        main.auto.timer_exists, main.auto.set_timer = lambda: True, asked.append
        try:
            window = main.MilBackWindow()
            window.current_profile_name = None
            window.close()
        finally:
            main.auto.timer_exists, main.auto.set_timer = real
        self.assertTrue(asked and asked[-1])

    # --- putting back
    def restore(self, pairs, clash):
        loop = test_engine.QEventLoop()
        out = []
        worker = restore.RestoreWorker(pairs, clash)
        worker.done.connect(lambda r: (out.append(r), loop.quit()))
        worker.start()
        loop.exec()
        worker.wait(10000)
        return out[0]

    def test_restore_everything_after_losing_it(self):
        write(os.path.join(self.src, "a.txt"), b"one")
        write(os.path.join(self.src, "sub", "b.txt"), b"two")
        self.run_jobs([self.job()], versioning=VERSION_KEEP)
        write(os.path.join(self.src, "a.txt"), b"changed")
        self.run_jobs([self.job()], versioning=VERSION_KEEP)
        test_engine.shutil.rmtree(self.src)
        manifest = places.read_manifest(self.dst)
        backup = os.path.join(self.dst, "Data")
        self.assertEqual(restore.home_of(os.path.join(backup, "sub", "b.txt"), self.dst, manifest),
                         os.path.join(self.src, "sub", "b.txt"))
        r = self.restore([(backup, restore.home_of(backup, self.dst, manifest))], restore.KEEP_CURRENT)
        self.assertEqual((r["restored"], r["errors"]), (2, []))
        self.assertEqual(sorted(tree(self.src)), ["a.txt", "sub/b.txt"])
        old = restore.versions(os.path.join(backup, "a.txt"))
        self.assertEqual(open(old[0][1]).read(), "one")

    def test_restore_never_loses_what_is_there(self):
        write(os.path.join(self.src, "a.txt"), b"old")
        self.run_jobs([self.job()])
        write(os.path.join(self.src, "a.txt"), b"new work")
        os.utime(os.path.join(self.src, "a.txt"), (9e8, 9e8))
        pairs = [(os.path.join(self.dst, "Data"), self.src)]
        r = self.restore(pairs, restore.KEEP_CURRENT)
        self.assertEqual((r["kept"], open(os.path.join(self.src, "a.txt")).read()), (1, "new work"))
        r = self.restore(pairs, restore.REPLACE)
        self.assertEqual(r["renamed"], 1)
        self.assertEqual(open(os.path.join(self.src, "a.txt")).read(), "old")
        other = [f for f in os.listdir(self.src) if "before restoring" in f]
        self.assertEqual(open(os.path.join(self.src, other[0])).read(), "new work")

    def test_home_folder_can_have_another_name(self):
        real = places.HOME
        try:
            places.HOME = "/home/anna"
            short = places.shorten("/home/anna/Documents")
            places.HOME = "/home/anna2"
            m = {"folders": [{"from": short, "folder": "Documents"}]}
            self.assertEqual(restore.home_of("/b/Documents/x", "/b", m), "/home/anna2/Documents/x")
        finally:
            places.HOME = real

    def test_a_damaged_note_is_no_problem(self):
        write(os.path.join(self.dst, places.MANIFEST), b"{nonsense")
        self.assertEqual(places.read_manifest(self.dst), {})
        write(os.path.join(self.src, "a"))
        self.run_jobs([self.job()])
        with open(os.path.join(self.dst, places.MANIFEST)) as f:
            self.assertEqual(json.load(f)["folders"][0]["folder"], "Data")


del EngineCase

if __name__ == "__main__":
    unittest.main()
