#!/usr/bin/env python3
"""
SaveSync - keep save game folders in sync across launchers.

For each game defined in the config file, SaveSync:

  1. Scans every save folder and picks the "newest" one, meaning the folder
     that contains the most recently modified file.
  2. If any other folder differs from it, zips a backup of the newest folder
     and deletes the oldest backups beyond `keep_backups`.
  3. Mirrors the newest folder onto the others: changed or missing files are
     copied, and files that don't exist in the newest folder are deleted.

Usage:
    python savesync.py                    # uses savesync.toml next to the script
    python savesync.py -c other.toml      # use a different config file
    python savesync.py --dry-run          # show what would happen, change nothing
    python savesync.py --game "My Game"   # only sync one game
    python savesync.py --no-pause         # don't wait for a key press at the end

Requires Python 3.11+ (or Python 3.8+ with `pip install tomli`).
"""

import argparse
import fnmatch
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path

# TOML parsing: built in from Python 3.11, otherwise needs the tomli package.
try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        sys.exit("Python 3.11+ is required (or run: pip install tomli).")

# ---------------------------------------------------------------------------
# Constants and type aliases
# ---------------------------------------------------------------------------

# FAT/exFAT drives store modification times with 2 second resolution, so two
# files whose times differ by less than this are treated as the same age.
MTIME_TOLERANCE = 2.0

# Snapshot of a folder: {relative posix path: (size in bytes, mtime)}
FileMap = dict[str, tuple[int, float]]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def expand(path: str) -> Path:
    """Expand ~ and environment variables, and return an absolute Path."""
    return Path(os.path.expandvars(os.path.expanduser(path))).resolve()


def safe_name(name: str) -> str:
    """Turn a game name into something safe to use as a folder name."""
    return re.sub(r"[^\w.\- ]+", "_", name).strip() or "game"


def is_ignored(filename: str, patterns: list[str]) -> bool:
    """True if the filename matches any ignore pattern (e.g. '*.tmp')."""
    return any(fnmatch.fnmatch(filename, pattern) for pattern in patterns)


def fmt_time(timestamp: float) -> str:
    """Format a timestamp for display, or 'never' if there isn't one."""
    if not timestamp:
        return "never"
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Scanning and comparing folders
# ---------------------------------------------------------------------------

def scan(root: Path, ignore: list[str]) -> FileMap:
    """
    Walk a folder and return every non-ignored file as
    {relative posix path: (size, mtime)}.

    A missing folder returns an empty map, which lets the rest of the script
    treat "doesn't exist yet" the same as "has no files".
    """
    files: FileMap = {}
    if not root.is_dir():
        return files

    for dirpath, _dirnames, filenames in os.walk(root):
        for filename in filenames:
            if is_ignored(filename, ignore):
                continue
            full_path = Path(dirpath) / filename
            try:
                stat = full_path.stat()
            except OSError:
                continue  # file vanished or is unreadable; skip it
            relative = full_path.relative_to(root).as_posix()
            files[relative] = (stat.st_size, stat.st_mtime)

    return files


def latest_mtime(files: FileMap) -> float:
    """The most recent modification time among the files (0 if none)."""
    return max((mtime for _size, mtime in files.values()), default=0.0)


def differs(a: tuple[int, float], b: tuple[int, float]) -> bool:
    """True if two files differ in size or in modification time."""
    return a[0] != b[0] or abs(a[1] - b[1]) > MTIME_TOLERANCE


def plan_sync(src: FileMap, dst: FileMap) -> tuple[list[str], list[str]]:
    """
    Work out what it takes to make `dst` an exact mirror of `src`.

    Returns (files to copy, files to delete), both as sorted relative paths.
    """
    to_copy = [
        rel for rel, meta in src.items()
        if rel not in dst or differs(meta, dst[rel])
    ]
    to_delete = [rel for rel in dst if rel not in src]
    return sorted(to_copy), sorted(to_delete)


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------

def make_backup(game: str, source: Path, ignore: list[str],
                backup_root: Path, keep: int) -> Path:
    """
    Zip the source folder into backup_root/<game>/<timestamp>.zip, then
    delete the oldest zips so that at most `keep` remain.

    The zip is written under a temporary name and renamed when finished, so
    an interrupted run never leaves a half-written .zip behind.
    """
    game_dir = backup_root / safe_name(game)
    game_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    final = game_dir / f"{stamp}.zip"
    partial = game_dir / f"{stamp}.zip.tmp"

    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in scan(source, ignore):
            archive.write(source / relative, relative)
        # Record where the files came from, in case you need to restore them.
        archive.writestr("MANIFEST.txt", f"source = {source}\n")
    partial.replace(final)

    # Prune: timestamped names sort chronologically, so the oldest come first.
    backups = sorted(game_dir.glob("*.zip"))
    excess = backups[:-keep] if keep > 0 else backups
    for old in excess:
        old.unlink()
        print(f"    pruned old backup {old.name}")

    return final


# ---------------------------------------------------------------------------
# Syncing
# ---------------------------------------------------------------------------

def remove_empty_dirs(root: Path) -> None:
    """Remove empty subfolders (bottom-up), but never the root itself."""
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        folder = Path(dirpath)
        if folder != root:
            try:
                folder.rmdir()  # only succeeds if the folder is empty
            except OSError:
                pass


def apply_sync(src_root: Path, dst_root: Path,
               to_copy: list[str], to_delete: list[str]) -> None:
    """Copy and delete files so that dst_root mirrors src_root."""
    dst_root.mkdir(parents=True, exist_ok=True)

    for relative in to_copy:
        target = dst_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # copy2 keeps the modification time, so the next run sees these files
        # as identical instead of re-copying them forever.
        shutil.copy2(src_root / relative, target)

    for relative in to_delete:
        try:
            (dst_root / relative).unlink()
        except FileNotFoundError:
            pass

    remove_empty_dirs(dst_root)


def sync_game(game: dict, backup_root: Path, default_keep: int,
              global_ignore: list[str], dry_run: bool) -> None:
    """Run the full find-newest / back up / mirror cycle for one game."""
    name = game["name"]
    dirs = [expand(p) for p in game["paths"]]
    ignore = global_ignore + list(game.get("ignore", []))
    keep = int(game.get("keep_backups", default_keep))

    print(f"\n== {name} ==")

    # Scan every folder once and show a summary of each.
    scans = {d: scan(d, ignore) for d in dirs}
    for d in dirs:
        if d.is_dir():
            state = (f"{len(scans[d])} files, "
                     f"latest change {fmt_time(latest_mtime(scans[d]))}")
        else:
            state = "missing"
        print(f"  {d}  [{state}]")

    # The newest folder holds the most recently modified file. max() returns
    # the first maximum, so a tie goes to the folder listed first in the config.
    newest = max(dirs, key=lambda d: latest_mtime(scans[d]))

    # Safety check: if there's nothing to copy from, do nothing rather than
    # risk mirroring an empty folder over real saves.
    if not scans[newest]:
        print("  All folders are empty or missing - nothing to sync.")
        return
    print(f"  Newest: {newest}")

    # Work out what each of the other folders needs.
    plans: dict[Path, tuple[list[str], list[str]]] = {}
    for d in dirs:
        if d == newest:
            continue
        to_copy, to_delete = plan_sync(scans[newest], scans[d])
        if to_copy or to_delete:
            plans[d] = (to_copy, to_delete)

    if not plans:
        print("  Already in sync.")
        return

    # Back up before touching anything. If the backup fails, skip this game
    # entirely so the saves are never modified without a safety copy.
    if dry_run:
        print("  [dry run] no changes will be made.")
        print(f"  [dry run] would back up {newest} "
              f"to {backup_root / safe_name(name)}")
    else:
        try:
            backup = make_backup(name, newest, ignore, backup_root, keep)
            print(f"  Backup: {backup}")
        except Exception as error:
            print(f"  ERROR: backup failed ({error}); skipping this game.",
                  file=sys.stderr)
            return

    # Mirror the newest folder onto each of the others.
    for d, (to_copy, to_delete) in plans.items():
        print(f"  -> {d}: {len(to_copy)} to copy, {len(to_delete)} to delete")
        if dry_run:
            for relative in to_copy:
                print(f"       copy   {relative}")
            for relative in to_delete:
                print(f"       delete {relative}")
        else:
            apply_sync(newest, d, to_copy, to_delete)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config(path: Path) -> dict:
    """Load the TOML config and check the required settings are present."""
    with open(path, "rb") as file:
        config = tomllib.load(file)

    if "backup_dir" not in config:
        sys.exit("Config error: 'backup_dir' is required.")

    games = config.get("games", [])
    if not games:
        sys.exit("Config error: add at least one [[games]] entry.")

    for game in games:
        if "name" not in game or len(game.get("paths", [])) < 2:
            sys.exit("Config error: each game needs a 'name' and at least "
                     f"2 'paths' (problem near: {game.get('name', '?')}).")

    return config


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync save game folders across launchers.")
    parser.add_argument(
        "-c", "--config", type=Path,
        default=Path(__file__).with_name("savesync.toml"),
        help="config file (default: savesync.toml next to this script)")
    parser.add_argument(
        "-n", "--dry-run", action="store_true",
        help="show what would happen without changing anything")
    parser.add_argument(
        "-g", "--game",
        help="only sync the game with this name")
    parser.add_argument(
        "--no-pause", action="store_true",
        help="exit immediately instead of waiting for a key press")
    args = parser.parse_args()

    if not args.config.is_file():
        sys.exit(f"Config not found: {args.config}")

    config = load_config(args.config)
    backup_root = expand(config["backup_dir"])
    keep = int(config.get("keep_backups", 5))
    global_ignore = list(config.get("ignore", []))

    games = config["games"]
    if args.game:
        games = [g for g in games if g["name"].lower() == args.game.lower()]
        if not games:
            sys.exit(f"No game named '{args.game}' in config.")

    for game in games:
        sync_game(game, backup_root, keep, global_ignore, args.dry_run)

    print("\nDone.")


def wait_for_key() -> None:
    """
    Block until any key is pressed, so a console window doesn't close before
    the output can be read. Skipped when not running in a terminal.
    """
    if not sys.stdin or not sys.stdin.isatty():
        return

    print("\nPress any key to exit...", end="", flush=True)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.getch()
        else:
            # Put the terminal in single-character mode, read one key, then
            # restore the original settings.
            import termios
            import tty
            fd = sys.stdin.fileno()
            original = termios.tcgetattr(fd)
            try:
                tty.setcbreak(fd)
                sys.stdin.read(1)
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, original)
    except (KeyboardInterrupt, EOFError):
        pass
    print()


if __name__ == "__main__":
    try:
        main()
    finally:
        # Runs after errors too, so error messages stay on screen.
        # (sys.argv is checked directly because argparse may not have run.)
        if "--no-pause" not in sys.argv:
            wait_for_key()
