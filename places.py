"""Folders, disks and the note that a backup carries about where it came from."""
import json
import os
import subprocess

MANIFEST = ".milback.json"
HOME = os.path.expanduser("~")


def shorten(path):
    """~/Documents instead of /home/anna/Documents: on another PC, or after a new
    installation, the user can have another name."""
    home = os.path.realpath(HOME)
    if path in (HOME, home):
        return "~"
    for start in (HOME, home):
        if path.startswith(start + os.sep):
            return "~" + path[len(start):]
    return path


def full(path):
    return HOME + path[1:] if path == "~" or path.startswith("~/") else path


def read_manifest(folder):
    try:
        with open(os.path.join(folder, MANIFEST), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and isinstance(data.get("folders"), list) else {}


def own_folder(kind, fallback):
    """The user's Documents, Pictures and so on, whatever they're called."""
    try:
        path = subprocess.run(["xdg-user-dir", kind], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        path = ""
    if not path or path.rstrip("/") == HOME:
        path = os.path.join(HOME, fallback)
    return path


def disks():
    """Disks to keep a backup on: everything that's mounted, except the disk with
    the system. An external disk that isn't opened yet is there too, without a
    folder."""
    try:
        out = subprocess.run(
            ["lsblk", "-J", "-b", "-o", "PATH,LABEL,UUID,FSTYPE,MOUNTPOINTS,SIZE,RM,HOTPLUG,MODEL,PKNAME"],
            capture_output=True, text=True, timeout=10).stdout
        tree = json.loads(out)["blockdevices"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return []
    found = []

    def look(device, model):
        model = (device.get("model") or model or "").strip()
        mounts = [m for m in device.get("mountpoints") or [] if m]
        good = [m for m in mounts if m.startswith(("/media/", "/run/media/", "/mnt/"))]
        if good:
            space = os.statvfs(good[0])
            top = os.path.join(good[0], "MilBack")
            found.append({"name": device.get("label") or model or "Disk", "folder": good[0],
                          "uuid": device.get("uuid") or "", "type": device.get("fstype") or "",
                          "free": space.f_bavail * space.f_frsize,
                          "total": space.f_blocks * space.f_frsize,
                          "read_only": bool(space.f_flag & os.ST_RDONLY),
                          "writable": os.access(top if os.path.isdir(top) else good[0], os.W_OK),
                          "removable": bool(device.get("hotplug") or device.get("rm"))})
        elif not mounts and not device.get("children") and (device.get("hotplug") or device.get("rm")) \
                and device.get("fstype") in ("ext4", "ext3", "btrfs", "xfs", "ntfs", "exfat", "vfat"):
            found.append({"name": device.get("label") or model or "Disk", "folder": "",
                          "uuid": device.get("uuid") or "", "type": device["fstype"], "device": device["path"],
                          "free": 0, "total": int(device.get("size") or 0), "removable": True})
        for child in device.get("children") or []:
            look(child, model)

    for device in tree:
        look(device, "")
    return sorted(found, key=lambda d: (not d["removable"], d["name"]))


def open_disk(disk):
    """Opens a disk that's connected but not opened. Returns its folder, or ""."""
    if disk["folder"]:
        return disk["folder"]
    try:
        r = subprocess.run(["udisksctl", "mount", "--no-user-interaction", "-b", disk["device"]],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip().rstrip(".").partition(" at ")[2]


def backups():
    """Every backup that MilBack made on a disk that's connected now."""
    found = []
    for disk in disks():
        disk["folder"] = open_disk(disk)
        if not disk["folder"]:
            continue
        top = os.path.join(disk["folder"], "MilBack")
        folders = [disk["folder"], top]
        try:
            folders += [e.path for e in os.scandir(top) if e.is_dir()]
        except OSError:
            pass
        for folder in folders:
            data = read_manifest(folder)
            if data:
                found.append((disk, folder, data))
    return found
