"""Helpers for the post-export popup: detect when a file lives on a removable drive and eject it.

Pure Python (no GTK) so it can be tested on its own. Uses /proc/self/mountinfo, sysfs and udisksctl.
"""
import os
import shutil
import subprocess


def _unescape(field):
    """mountinfo escapes spaces and a few other characters as octal (\\040)."""
    out, i = [], 0
    while i < len(field):
        if field[i] == "\\" and i + 3 < len(field) + 0 and field[i + 1:i + 4].isdigit():
            out.append(chr(int(field[i + 1:i + 4], 8)))
            i += 4
        else:
            out.append(field[i])
            i += 1
    return "".join(out)


def _mounts(mountinfo_path="/proc/self/mountinfo"):
    """Yields (mount_point, device) for every mount that has a /dev source."""
    with open(mountinfo_path) as f:
        for line in f:
            left, _, right = line.partition(" - ")
            left_fields, right_fields = left.split(), right.split()
            if len(left_fields) < 5 or len(right_fields) < 2:
                continue
            yield _unescape(left_fields[4]), _unescape(right_fields[1])


def _disk_for(device):
    """Maps /dev/sdb1 -> ('sdb1', 'sdb'); returns (partition_name, whole_disk_name)."""
    name = os.path.basename(os.path.realpath(device))
    sys_path = os.path.realpath(f"/sys/class/block/{name}")
    if os.path.exists(os.path.join(sys_path, "partition")):
        return name, os.path.basename(os.path.dirname(sys_path))
    return name, name


def _is_removable(mount_point, device):
    # Drives the desktop mounted for the user live here (udisks): a reliable sign it's removable.
    if mount_point.startswith("/run/media/"):
        return True
    try:
        _, disk = _disk_for(device)
        sys_path = os.path.realpath(f"/sys/class/block/{disk}")
        with open(os.path.join(sys_path, "removable")) as f:
            if f.read().strip() == "1":
                return True
        return "/usb" in sys_path
    except OSError:
        return False


def find_removable(path, mountinfo_path="/proc/self/mountinfo"):
    """Returns {'mount_point', 'device', 'disk_device', 'label'} when `path` is on a removable drive."""
    try:
        real = os.path.realpath(path)
        best = None
        for mount_point, device in _mounts(mountinfo_path):
            if not device.startswith("/dev/") or mount_point == "/":
                continue
            prefix = mount_point.rstrip("/") + "/"
            if (real == mount_point or real.startswith(prefix)) and (best is None or len(mount_point) > len(best[0])):
                best = (mount_point, device)
        if best is None or not _is_removable(*best):
            return None
        mount_point, device = best
        _, disk = _disk_for(device)
        return {
            "mount_point": mount_point,
            "device": device,
            "disk_device": f"/dev/{disk}",
            "label": os.path.basename(mount_point.rstrip("/")) or mount_point,
        }
    except Exception:
        return None


def can_eject():
    return shutil.which("udisksctl") is not None


def eject(info):
    """Unmounts and powers off the drive. Blocking: call from a worker thread. Returns (ok, message)."""
    udisksctl = shutil.which("udisksctl")
    if not udisksctl:
        return False, "udisksctl is not installed."
    try:
        os.sync()
        unmount = subprocess.run([udisksctl, "unmount", "-b", info["device"]],
                                 capture_output=True, text=True, timeout=60)
        if unmount.returncode != 0:
            msg = (unmount.stderr or unmount.stdout).strip()
            if "busy" in msg.lower():
                msg = "The drive is still in use by another program."
            return False, msg or "Could not unmount the drive."
        # Powering off is best-effort: some card readers can't do it, but the unmount already made it safe.
        subprocess.run([udisksctl, "power-off", "-b", info["disk_device"]],
                       capture_output=True, text=True, timeout=60)
        return True, "Safe to remove."
    except subprocess.TimeoutExpired:
        return False, "Timed out while ejecting."
    except OSError as e:
        return False, str(e)
