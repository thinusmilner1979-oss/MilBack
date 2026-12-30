# Changes

## 1.2.0

New:

* A simple first screen: what, where and when. The window that was there before is
  behind **Advanced**. If you have backups from an older version, MilBack opens
  that window as before.
* **Put files back**: everything, a folder, one file, or an older version of it.
* Scheduled backups start by themselves with the `.deb` package, once the disk is
  connected.
* It checks for room before the first copy.
* Patterns for files to leave out, per profile or per folder (in the profile file).

Fixed:

* A link to a folder that contains the source was followed. With Wine, backing up
  the home folder tried to copy the whole disk.
* A scheduled backup counted as done when its disk wasn't connected, so it was
  skipped until the next day or week.
* Two source folders with the same name and the same destination were mixed up, and
  Exact Sync could delete files of one of them. The second one now gets its own
  folder, for example `Photos (two)`. **If you had this**, the next run puts the
  second folder's files there. The mixed folder gets the first one's files again;
  with **Fast incremental** on, turn that off for one run.
* A folder was sometimes only backed up under the name of a link to it.
* A mirror could delete the copy of another job inside its own folder.
* A link to the backup disk inside the source could back up the backup.
