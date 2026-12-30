import argparse
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import auto
import profiles as profile_store
from runlog import load_status
from version import __version__, version_string


def run_profile(name, profile, dry_run=False, quiet=False):
    from PyQt6.QtCore import QEventLoop

    from engine import BackupWorker
    settings = profile_store.to_settings(profile)
    settings["dry_run"] = dry_run
    worker = BackupWorker(settings, name)
    if not quiet:
        worker.progress_update.connect(lambda line: print(line, flush=True))
    worker.error_found.connect(lambda line: print(line, file=sys.stderr, flush=True))

    loop = QEventLoop()
    worker.finished.connect(lambda *_: loop.quit())
    worker.start()
    loop.exec()
    worker.wait(30000)

    status = load_status().get(name, {})
    failed = status.get("files_failed", 0) + status.get("scan_errors", 0)
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="milback-cli",
        description=f"Run MilBack profiles without the GUI. ({version_string()})")
    parser.add_argument("profile", nargs="?",
                        help="profile name; omit to run every scheduled profile "
                             "that is currently due")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would happen without writing anything")
    parser.add_argument("--all", action="store_true",
                        help="run every profile regardless of schedule")
    parser.add_argument("--auto", action="store_true",
                        help="what the timer does: run what is due and whose disk "
                             "is connected, and tell the user on the desktop if "
                             "something is wrong")
    parser.add_argument("--list", action="store_true",
                        help="list profiles and their last run")
    parser.add_argument("--quiet", action="store_true",
                        help="only print errors")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    if args.auto:
        return auto.run(run_profile)

    from PyQt6.QtCore import QCoreApplication
    # Kept in a local: an unreferenced QCoreApplication is collected, and the
    # event loop the worker needs then refuses to start.
    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    assert app is not None

    all_profiles = profile_store.load()
    status = load_status()

    if args.list:
        if not all_profiles:
            print(f"No profiles in {profile_store.CONFIG_FILE}")
            return 0
        for name, profile in sorted(all_profiles.items()):
            record = status.get(name, {})
            when = record.get("finished")
            stamp = ("never" if not when else
                     time.strftime("%Y-%m-%d %H:%M", time.localtime(when)))
            print(f"{name}\t{profile.get('sched_type', 'Manual')}\tlast run: {stamp}")
        return 0

    if args.profile:
        if args.profile not in all_profiles:
            print(f"No such profile: {args.profile}", file=sys.stderr)
            return 2
        selected = [(args.profile, all_profiles[args.profile])]
    elif args.all:
        selected = sorted(all_profiles.items())
    else:
        selected = []
        for name, profile in sorted(all_profiles.items()):
            if profile_store.is_due(profile, profile_store.last_done(status.get(name))):
                selected.append((name, profile))
        if not selected and not args.quiet:
            print("Nothing is due.")

    lock = auto.lock()
    if lock is None:
        print("Another backup is running.", file=sys.stderr)
        return 3
    worst = 0
    for name, profile in selected:
        if not args.quiet:
            print(f"=== {name} ===", flush=True)
        worst = max(worst, run_profile(name, profile_store.resolve(profile), args.dry_run, args.quiet))
    return worst


if __name__ == "__main__":
    sys.exit(main())
