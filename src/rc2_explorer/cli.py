"""Load waypoint missions onto a DJI RC 2, and browse its storage."""

import argparse
import sys
from pathlib import Path

from . import config, missions
from .mtp import MTP, MTPError, Storage


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def date(s):  # MTP dates look like 20261223T221100
    return f"{s[:4]}-{s[4:6]}-{s[6:8]} {s[9:11]}:{s[11:13]}" if len(s) >= 13 else "-"


def cmd_info(mtp, args):
    for key, value in mtp.device_info().items():
        print(f"{key:13} {value}")
    storages = mtp.storages()
    for s in storages:
        print(f"/{s.name}  {human(s.free)} free of {human(s.capacity)}")
    if not storages:
        print("No storage exposed. Unlock the RC 2 and choose File Transfer over USB.")


def cmd_ls(mtp, args):
    if not args.path.strip("/"):
        for s in mtp.storages():
            print(f"{s.name}/")
        return
    for e in mtp.list(mtp.resolve(args.path)):
        size = "-" if e.is_dir else human(e.size)
        print(f"{size:>10}  {date(e.modified):16}  {e.name}{'/' if e.is_dir else ''}")


def cmd_tree(mtp, args):
    def walk(node, depth):
        for e in mtp.list(node):
            label = f"{e.name}/" if e.is_dir else f"{e.name}  ({human(e.size)})"
            print("  " * depth + label)
            if e.is_dir and depth < args.depth:
                walk(e, depth + 1)

    roots = [mtp.resolve(args.path)] if args.path.strip("/") else mtp.storages()
    for root in roots:
        print(f"{root.name}/")
        walk(root, 1)


def pull(mtp, node, dest, max_size=None, exclude=()):
    # Names come from the device, so don't let one escape the destination.
    if node.name in ("", ".", "..") or "/" in node.name or "\0" in node.name:
        raise MTPError(f"Unsafe name on device: {node.name!r}")
    target = dest / node.name
    if isinstance(node, Storage) or node.is_dir:
        target.mkdir(parents=True, exist_ok=True)
        for child in mtp.list(node):
            if child.name not in exclude:
                pull(mtp, child, target, max_size, exclude)
        return
    if max_size is not None and node.size > max_size:
        print(f"skip (too big) {target}  ({human(node.size)})")
        return
    if target.exists():
        print(f"skip (exists)  {target}")
        return
    dest.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    try:
        with part.open("wb") as f:
            mtp.download(node, f.write)
        part.rename(target)
    finally:
        part.unlink(missing_ok=True)
    print(f"{human(node.size):>10}  {target}")


def cmd_pull(mtp, args):
    max_size = None if args.max_mb is None else args.max_mb * 1_000_000
    pull(mtp, mtp.resolve(args.path), args.dest, max_size, args.exclude)


def label_index(cfg):
    """{lowercased label: lowercased uuid} for choose()."""
    return {name.lower(): uuid.lower() for uuid, name in cfg["missions"].items()}


def cmd_missions(mtp, args):
    cfg = config.load(args.config)
    found = missions.missions(mtp)
    for folder, kmz in found:
        label = config.label_of(cfg, folder.name) or "-"
        print(f"{label:12}  {folder.name}  {date(kmz.modified):16}  {human(kmz.size)}")
    if not found:
        print("No missions. Save a waypoint mission in DJI Fly first.")


def cmd_name(mtp, args):
    cfg = config.load(args.config)
    folder, _ = missions.choose(missions.missions(mtp), args.mission, label_index(cfg))
    config.set_label(cfg, folder.name, args.label)
    config.save(cfg, args.config)
    print(f"Labelled {folder.name}  ->  {args.label}")


def cmd_load(mtp, args):
    cfg = config.load(args.config)
    mission_id, backup = missions.load(
        mtp, args.kmz.read_bytes(), args.mission, args.backup_dir, label_index(cfg)
    )
    print(f"Loaded {args.kmz.name} into mission {mission_id} (verified)")
    print(f"Previous mission saved to {backup}")


def cmd_clone(mtp, args):
    record = args.backup_dir / "clones.txt"
    if args.remove:
        count = missions.remove_clone(mtp, args.remove, record)
        print(f"Deleted {count} folder(s) for test copy {args.remove}")
        return
    old_id, new_id = missions.clone(
        mtp, args.mission, record, label_index(config.load(args.config))
    )
    print(f"Copied mission {old_id}\n            to {new_id} (verified)")
    print("Restart DJI Fly and check whether a second mission is listed.")
    print(f"To delete the copy: rc2 clone --remove {new_id}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="rc2", description=__doc__)
    parser.add_argument("--config", type=Path, default=config.DEFAULT_PATH,
                        help="local configuration file (default: rc2.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("planner", help="open the local polygon flight planner")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="only print the local URL")

    p = sub.add_parser("terrain", help="check and correct waypoint heights without USB")
    p.add_argument("plans", type=Path, nargs="+", metavar="KMZ")
    p.add_argument("--takeoff", type=float, nargs=2, metavar=("LAT", "LON"))
    p.add_argument("--agl", type=float, help="override original AGL targets in metres")
    p.add_argument("--tolerance", type=float, help="maximum modeled error in metres (default 3)")
    p.add_argument("--dem", type=Path, help="local elevation GeoTIFF in metres")
    p.add_argument("--output-dir", type=Path, help="default: corrected/ beside each input")
    p.add_argument("--report", action="store_true", help="save CSV and interactive HTML")
    p.add_argument("--write", action="store_true", help="save corrected KMZ and reports")

    p = sub.add_parser("missions", help="list waypoint missions saved in DJI Fly")
    p.set_defaults(run=cmd_missions)

    p = sub.add_parser("name", help="give a saved mission a local label")
    p.add_argument("mission", help="mission ID, the start of it, or an existing label")
    p.add_argument("label")
    p.set_defaults(run=cmd_name)

    p = sub.add_parser("load", help="replace a saved mission with your .kmz")
    p.add_argument("kmz", type=Path)
    p.add_argument("-m", "--mission", help="mission ID, or the start of it")
    p.add_argument("--backup-dir", type=Path, default=Path("backups"))
    p.set_defaults(run=cmd_load)

    p = sub.add_parser("clone", help="experiment: copy a mission to a new ID")
    group = p.add_mutually_exclusive_group()
    group.add_argument("-m", "--mission", help="mission ID, or the start of it")
    group.add_argument("--remove", metavar="ID", help="delete a copy made by clone")
    p.add_argument("--backup-dir", type=Path, default=Path("backups"))
    p.set_defaults(run=cmd_clone)

    p = sub.add_parser("info", help="device details and storage space")
    p.set_defaults(run=cmd_info)

    p = sub.add_parser("ls", help="list a folder")
    p.add_argument("path", nargs="?", default="/")
    p.set_defaults(run=cmd_ls)

    p = sub.add_parser("tree", help="list folders recursively")
    p.add_argument("path", nargs="?", default="/")
    p.add_argument("-d", "--depth", type=int, default=2)
    p.set_defaults(run=cmd_tree)

    p = sub.add_parser("pull", help="copy a file or folder to this computer")
    p.add_argument("path")
    p.add_argument("dest", nargs="?", type=Path, default=Path("downloads"))
    p.add_argument("--max-mb", type=float, help="skip files larger than this")
    p.add_argument("--exclude", action="append", default=[], metavar="NAME",
                   help="skip files and folders with this name (repeatable)")
    p.set_defaults(run=cmd_pull)

    args = parser.parse_args(argv)
    if args.command == "pull" and not args.path.strip("/"):
        parser.error("pull needs a path that starts with a storage name")
    return args


def main():
    args = parse_args()
    if args.command == "planner":
        from .planner import serve

        return serve(args)
    if args.command == "terrain":
        from .terrain import run

        sys.exit(run(args))

    from .usb_transport import USBTransport

    try:
        with MTP(USBTransport()) as mtp:
            args.run(mtp, args)
    except (MTPError, OSError) as e:  # pyusb's USBError is an OSError
        sys.exit(f"rc2: {e}")
    except KeyboardInterrupt:
        sys.exit("rc2: interrupted")
