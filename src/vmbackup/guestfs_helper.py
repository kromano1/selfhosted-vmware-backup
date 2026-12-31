"""Runs in its own process under the system Python, which has the libguestfs bindings.

Guest filesystems are untrusted input. They are parsed inside the libguestfs appliance (a
throwaway VM), never by this server's kernel. Speaks JSON lines on stdin and stdout.
"""

import json
import stat
import sys

import guestfs

g = guestfs.GuestFS(python_return_dict=True)
mounted = None


def guess(found):
    """Names for the volumes by looking at a few files. The full inspection takes minutes on an emulated processor."""
    names, os_name, fstab = {}, "", []
    for dev, fs in found.items():
        if fs in ("swap", "unknown", ""):
            continue
        try:
            g.mount_ro(dev, "/")
            if g.is_file("/etc/fstab", followsymlinks=True):
                names[dev] = "/"
                fstab += [ln.split() for ln in g.read_lines("/etc/fstab") if ln.strip() and not ln.startswith("#")]
                rel = [ln for ln in g.read_lines("/etc/os-release") if ln.startswith("PRETTY_NAME=")]
                os_name = rel[0].split("=", 1)[1].strip('"') if rel else "Linux"
            elif g.is_dir("/Windows/System32", followsymlinks=True):
                names[dev], os_name = "C:", os_name or "Windows"
        except RuntimeError:
            pass
        try:
            g.umount_all()
        except RuntimeError:
            pass
    for f in fstab:
        if len(f) > 1 and f[1].startswith("/") and f[1] != "/":
            for dev in found:
                try:
                    if f[0] in ("UUID=" + g.vfs_uuid(dev), "/dev/disk/by-uuid/" + g.vfs_uuid(dev), "LABEL=" + g.vfs_label(dev), dev):
                        names.setdefault(dev, f[1])
                except RuntimeError:
                    pass
    return names, os_name


def start(sockets, cpus):
    """Start the small machine that reads the disks. It fails now and then for no lasting reason, so try twice."""
    global g
    said = []
    for again in (True, False):
        for s in sockets:
            g.add_drive_opts("", readonly=1, format="raw", protocol="nbd", server=["unix:" + s])
        g.set_memsize(768)
        g.set_smp(cpus)
        try:
            return g.launch()
        except RuntimeError as e:
            if not again:  # the last lines say more than the general advice that comes with the error
                last = [x for x in "".join(said).splitlines() if x.strip()][-4:]
                raise RuntimeError(" | ".join([str(e).splitlines()[0], *last])[:1000]) from e
            g.close()  # one that did not start cannot be used again
            g = guestfs.GuestFS(python_return_dict=True)
            g.set_verbose(True)
            g.set_event_callback(lambda ev, h, text, nums: said.append(text), guestfs.EVENT_APPLIANCE | guestfs.EVENT_LIBRARY)


def do_open(sockets, quick=False, cpus=1):
    start(sockets, cpus)
    g.set_verbose(False)
    names, drives, os_name = {}, {}, ""
    found = g.list_filesystems() if quick else None
    if quick:
        names, os_name = guess(found)
    try:
        for root in [] if quick else g.inspect_os():
            os_name = g.inspect_get_product_name(root)
            for mp, dev in g.inspect_get_mountpoints(root).items():
                names[dev] = mp
            try:
                for letter, dev in g.inspect_get_drive_mappings(root).items():
                    drives[dev] = letter.upper() + ":"
            except RuntimeError:
                pass
    except RuntimeError:
        pass
    vols = []
    for dev, fs in (found or g.list_filesystems()).items():
        if fs in ("swap", "unknown", ""):
            continue
        v = {"id": dev, "fs": fs, "name": drives.get(dev) or names.get(dev) or dev, "label": "", "size": 0}
        try:
            v["label"] = g.vfs_label(dev)
        except RuntimeError:
            pass
        try:
            v["size"] = g.blockdev_getsize64(dev)
        except RuntimeError:
            pass
        vols.append(v)
    # The system disk first, then the largest. Boot partitions are rarely what anybody is looking for.
    vols.sort(key=lambda v: (v["name"] not in ("/", "C:"), v["name"].startswith("/boot"), -v["size"]))
    return {"os": os_name, "volumes": vols}


def use(volume):
    global mounted
    if mounted != volume:
        g.umount_all()
        mounted = None
        g.mount_ro(volume, "/")
        mounted = volume


def kind(mode):
    if stat.S_ISDIR(mode):
        return "d"
    if stat.S_ISREG(mode):
        return "f"
    if stat.S_ISLNK(mode):
        return "l"
    return "o"


def entries(path):
    """Yield (name, stat) without following links."""
    names = g.ls(path)
    for i in range(0, len(names), 1000):
        part = names[i : i + 1000]
        for n, s in zip(part, g.lstatnslist(path, part), strict=False):
            if s["st_ino"] != -1:
                yield n, s


def row(name, s):
    mode = s["st_mode"]
    return {
        "p": name, "k": kind(mode), "s": s["st_size"], "m": mode,
        "t": s["st_mtime_sec"] * 1000000000 + s["st_mtime_nsec"],
        "ct": s["st_ctime_sec"] * 1000000000 + s["st_ctime_nsec"],
        "u": s["st_uid"], "g": s["st_gid"],
    }  # fmt: skip


def join(a, b):
    return a.rstrip("/") + "/" + b


def do_ls(volume, path):
    use(volume)
    return sorted((row(n, s) for n, s in entries(path)), key=lambda e: (e["k"] != "d", e["p"].lower()))


def do_walk(volume, path, out):
    """List a tree into a local JSON-lines file, because it can be far too large for one reply."""
    use(volume)
    count = 0
    with open(out, "w") as f:
        stack = []
        st = g.lstatnslist("/", [path.strip("/")])[0] if path.strip("/") else None
        if st is not None:
            if st["st_ino"] == -1:
                return None
            r = row(path, st)
            if r["k"] == "l":
                r["l"] = g.readlink(path)
            f.write(json.dumps(r) + "\n")
            count += 1
            if r["k"] == "d":
                stack.append(path)
        else:
            stack.append("/")
        while stack:
            d = stack.pop()
            for n, s in entries(d):
                r = row(join(d, n), s)
                if r["k"] == "l":
                    try:
                        r["l"] = g.readlink(r["p"])
                    except RuntimeError:
                        r["l"] = ""
                if r["k"] == "d":
                    stack.append(r["p"])
                f.write(json.dumps(r) + "\n")
                count += 1
    return count


def do_download(volume, path, out):
    use(volume)
    g.download(path, out)
    return True


def do_part(volume, path, out, limit, tail):
    """The first or last bytes of an ordinary file. A pipe or device in the guest would block for ever."""
    use(volume)
    if not g.is_file(path, followsymlinks=True):
        raise RuntimeError("That is not a file")
    size = g.statns(path)["st_size"]
    n = min(size, limit)
    if n:
        g.download_offset(path, out, size - n if tail else 0, n)
    else:
        open(out, "w").close()
    return size


OPS = {"open": do_open, "ls": do_ls, "walk": do_walk, "download": do_download, "part": do_part}

for line in sys.stdin:
    req = json.loads(line)
    try:
        res = {"ok": OPS[req.pop("op")](**req)}
    except Exception as e:  # noqa: BLE001 - reported to the parent
        res = {"error": str(e)[:1000]}
    sys.stdout.write(json.dumps(res) + "\n")
    sys.stdout.flush()
