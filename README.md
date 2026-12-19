# SaveSync

Keep your game saves in sync across launchers (Steam, Heroic, Lutris, Epic, GOG, standalone installs). SaveSync finds the newest save folder, backs it up, and mirrors it onto the rest, so every launcher has your latest progress.

## Features

- Any number of save folders per game
- Newest copy wins (the folder with the most recently modified file)
- Rolling zip backups, oldest deleted automatically (default: keep 5)
- `--dry-run` to preview every copy and delete
- No dependencies; works on Windows and Linux

## Quick start

Requires Python 3.11+ (or `pip install tomli` on older versions).

1. Edit `savesync.toml` with your backup folder and save locations.
2. Preview: `python savesync.py --dry-run`
3. Run: `python savesync.py`

## Configuration

```toml
backup_dir = 'C:\Users\you\Documents\SaveBackups'
keep_backups = 5
ignore = ["*.tmp", "*.lock"]

[[games]]
name = "My Game"
paths = [
    'C:\Users\you\AppData\Roaming\LauncherA\MyGame\saves',
    'C:\Users\you\Games\LauncherB\MyGame\saves',
]
```

- Each game needs a `name` and at least two `paths`. Per-game `keep_backups` and `ignore` are optional.
- `~` and environment variables are expanded.
- Use single quotes for Windows paths with backslashes, or forward slashes in double quotes.
- Point at the folder that contains only the saves, since the whole folder is mirrored.

## How it works

1. The folder containing the most recently modified file is the source. Ties go to the path listed first.
2. If anything differs, that folder is zipped to `backup_dir/<game>/<timestamp>.zip` and old backups are pruned. If the backup fails, the game is skipped.
3. The source is mirrored onto the other folders: changed or missing files are copied, and extra files are deleted.

Backups are only made when something changes. If every folder is empty, nothing happens.

## Options

| Option | Description |
| --- | --- |
| `-c`, `--config PATH` | Use a different config file |
| `-n`, `--dry-run` | Show what would change without changing it |
| `-g`, `--game NAME` | Sync only this game |
| `--no-pause` | Don't wait for a key press before exiting |

The key-press pause is skipped automatically when not run from a terminal. Example Steam launch option:

```
python3 /path/to/savesync.py -g "My Game" --no-pause ; %command% ; python3 /path/to/savesync.py -g "My Game" --no-pause
```

## Caveats

- Mirroring deletes files that exist only in older folders, and backups contain only the newest folder. Try `--dry-run` first.
- Newest is judged by modification time, so a launcher that touches an old save can fool it.
- Don't run it while a game is running.
