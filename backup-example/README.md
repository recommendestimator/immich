# Immich Backup Script
This MD file serves to explain how all the scripts in this directory works, how the backup system operates, and how to properly recover Immich (both from the local & remote mirror).

### Basic Idea
The script makes a local copy on-disk, plus an offsite mirror. Nightly at 03:00, ~1h after Immich's own DB dump.

    /dev/sda1  /mnt/immich-hdd/library          live library
                    │  restic backup
                    ▼
    /dev/sda2  /mnt/immich-backup/restic-repo   local repo (30d / 12w / 12m)
                    │  rclone sync
                    ▼
               proton:.../restic-repo           offsite copy

#### DISCLAIMER
The local copy is part of a partition of the same physical drive. This implies the following:

- The restic repo covers **logical** loss.
    - accidental deletion
    - corruption
    - a bad Immich migration.
- Proton Drive is the **only** copy that survives physical drive failure.

This is why the backup script make extra sure to abort if smth looks wrong w/ the drive. If the drive is un-mounted, and rclone starts syncing w/ nothing, meaning the remote mirror gets wiped.

### Contents of this Directory
| File | Purpose |
|---|---|
| `backup-immich.sh` | Orchestractor for the backups. Runs as a cron job (3am daily). |
| `rclone-sync.py` | Watch-dog script, based around `rclone sync` (stdlib-only Python, ideally run w/ `uv`). |
| `backup-immich.log` | Main log (phase timestamps, `restic` output, watchdog summary) |
| `watchdog-logs/` | Full `rclone` log per-sync attempt (`rclone-tryN-<timestamp>.log`) |

### How the Job Runs
```bash
crontab -l

...
0 3 * * * .../Backups/backup-immich.sh
```
- Runs at 03:00 every night, ~1 hour after the 2am Immich DB dump job runs (that dump goes to`library/backups/`).

#### How the Backup Script Runs
In order of what it does:

1. **Guards** : flock (no overlap), both partitions mounted, marker files present (`library/upload/.immich`, `/mnt/immich-backup/.backup-target`),
    a DB dump newer than 48h exists. Any failure --> abort with an `ERROR` line, touch nothing.

2. **Local backup** : `restic backup` of the library, excluding `thumbs/` and `encoded-video/` (can be regenerated). DB dumps inside `library/backups/` ARE included.

3. **Retention** : `restic forget --keep-daily 30 --keep-weekly 12 --keep-monthly 12` nightly; `restic prune --max-unused 20%` on Sundays only.

4. **Remote sync** : `rclone-sync.py` mirrors the repo to Proton (uploads new packs, deletes pruned ones). `backup-immich.log` self-heals any stalls (see Troubleshooting).

5. **Cleanup** : `rclone cleanup proton:` (empty Proton trash).

Typical Elapsed Time: **~5 minutes**. If you do a bulk-upload a bunch of data onto Immich, may take **up to half a day**.

### Manual CMDs
#### DISCLAMER
Don't run these around 03:00, as cron may be active. The flock only protects the full script & a manual restic run can collide with it 
(and the script's `restic unlock` clears locks, including ones a manual run holds).

**Full pipeline (same as cron):**
```bash
tmux
./backup-immich.sh
```

**Local backup only** (adds a snapshot; no retention, no network):
```bash
export RESTIC_REPOSITORY="/mnt/immich-backup/restic-repo"
export RESTIC_PASSWORD_COMMAND="pass show restic/repo-pass"
restic backup /mnt/immich-hdd/library --exclude thumbs --exclude encoded-video
```

**Remote sync only** (pushes whatever the local repo currently holds; fetches rclone password from `pass`):
```bash
uv run rclone-sync.py --stall-minutes 5 --stats-seconds 30 \
    --transfers 4 --checkers 8 --tpslimit 12
```

### How to Restore
#### NOTE
Never `sudo restic`, as `sudo` strips the ENV vars, and it can't find the repo. Restore into a user-writable dir. Restored files keep their original absolute path under the target (`.../mnt/immich-hdd/library/...`). That is normal.

#### Metadata Restoration
Immich automatically makes dumps of its metadata (can be found in `/mnt/immich-hdd/library/backups/[HERE]`). Follow [their documentation](https://docs.immich.app/administration/backup-and-restore/) for how to use the dumps.

#### One file / one album / "undo to 15 days ago" (local repo)
```bash
export RESTIC_REPOSITORY="/mnt/immich-backup/restic-repo"
export RESTIC_PASSWORD_COMMAND="pass show restic/repo-pass"
restic snapshots    # pick an ID by date

# test restoration:
restic restore <id> --target ~/restore --include "*IMG_0014.heic"

# restore everything from that snapshot:
restic restore <id> --target ~/restore
```

#### Small restore from offsite
reads through rclone --> Proton; fine for a few files:
```bash
export RESTIC_REPOSITORY="rclone:proton:Personal/Immich-Backups/restic-repo"
export RESTIC_PASSWORD_COMMAND="pass show restic/repo-pass"
export RCLONE_CONFIG_PASS="$(pass show rclone/config-pass)"
restic snapshots
restic restore latest --target ~/restore --include "*somefile*"
```

#### Disaster: External drive dies
Replace drive, recreate partitions/fstab, then pull the whole repo down first (much faster than restoring file-by-file over the API):
```bash
rclone copy proton:Personal/Immich-Backups/restic-repo /mnt/immich-backup/restic-repo \
    --transfers 4 --tpslimit 12 --protondrive-replace-existing-draft=true

# then restore locally as above (RESTIC_REPOSITORY = the local path)
```

#### Disaster: laptop dead too
New machine: install `restic`, `rclone`, `uv`. Get the repo password from **Proton Pass** (the "restic repo password" item) if `pass` is gone; reconfigure the rclone Proton remote (Proton login + TOTP seed, also in Proton Pass). Then the drive-dead procedure above.

### After any file restore
- Restore the matching DB dump from the snapshot's `backups/*.sql.gz` via Immich's restore-from-backup flow (`podman/podman-compose`, not `docker`).
- Regenerate thumbnails/transcodes in Immich admin (they're excluded by design).

### Secrets
| Secret | Where | If lost |
|---|---|---|
| restic repo password | `pass show restic/repo-pass` + Proton Pass | **IRREPLACEABLE.** Both repo copies become unreadable. As a last-resort, this password should be in Proton Pass. |
| rclone config password | `pass show rclone/config-pass` + Proton Pass | Re-run `rclone config`. |
| Proton TOTP seed | rclone config + Proton Pass | Needed to rebuild the `rclone` remote on a new machine. |

### Common Troubleshooting Issues
- **`ERROR ... not mounted / marker gone`** : The code's guard did its job. Check the drive (`findmnt /mnt/immich-hdd /mnt/immich-backup`), fstab, power.
    - Nothing should be backed up / deleted; fix and re-run.
    
- **`ERROR no fresh DB dump`** : the 02:00 dump job failed (basically, the Immich's own DB dump job isn't working). Check it, as the code's guard refuses to snapshot files without a recent matching DB dump.

- **502 / 422 / 404 in rclone logs** : Normal Proton API flakiness. Not failures.

- **Sync stuck at 0 B/s** : Should be handled via `rclone-sync.py`'s watchdog logic. It snapshots rclone's stats (bytes, files, checks, listed, deleted) every 30 s; if the whole tuple is frozen for 5m, it kills rclone and resumes (max 8 attempts, 20 h budget). Listing/delete phases can't false-trigger because their counters move. Each attempt gets its own log in `watchdog-logs/`.

- **Killed restic run** : Leaves orphan packs (harmless). Sunday's prune reclaims them.

- **Stale repo locks**: `restic unlock` (the script also does this at start).

- **`already running`** : flock held by an active run. Wait, or check
  `ps aux | grep backup-immich`.

### Design Philosophy
- The mirrors used for backup are **restic mirrors**. restic contains the tools to allow the backup to be (1) optimized and (2) windowed (the 30-day window basically). rclone just handles moving local --> mirror.

- The **local restic repo is constructed**, and then **rclone syncs that mirror to Proton Drive**. Allows the local mirror to be made in a stable environment.

- The rclone section of the script is **wrapped around `rclone-sync.py`, a watchdog script**. Proton API is very prone to causing hangs during an `rclone` hang. The traditional `--timeout` or `--contimeout` flags that `rclone` has doesn't catch this. The py script account for this, by simply looking at the transfer stats, and restarting any rclone run that appears to be hung.
    - For specifics on this issue, look at Proton-API-Bridge#8 & go-proton-api#9 PR requests in GitHub. These PRs talk about these issues. As of Dec 2026, these PRs are still un-merged.
    - Basically, Proton's API is still in-beta, which is why the script accounts for this instability.

- Uses **`rclone sync`, not `rclone copy`**. This ensures locally pruned data also gets deleted in Proton Drive. Else the remote mirror will fill up with old data.
