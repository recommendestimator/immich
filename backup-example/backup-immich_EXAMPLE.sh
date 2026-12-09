#!/usr/bin/env bash
# -----------------------------------------------------------------
#   backup-immich.sh
#
#   restic local + watchdog-synced Proton offsite
#   Backs up the immich library to:
#       - A local mirror (BACKUP_DIR)
#       - Remote mirror (Proton Drive, via rclone [wrapper watch-dog script, to catch hangs])
# -----------------------------------------------------------------
set -euo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"


#
# VARS
#
LIBRARY_MOUNT=/path/to/immich-mount
BACKUP_MOUNT=/path/to/backup-mount
LIBRARY="$LIBRARY_MOUNT/library"
REPO="$BACKUP_MOUNT/restic-repo"

cd "$BACKUP_DIR"


#
# HELPER FUNCTIONS
#
log(){ printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }


#
# MAIN METHOD
#

# Prevent the code from running over itself.
exec 9>/tmp/immich-backup.lock
flock -n 9 || { echo "already running"; exit 0; }

# Make sure all local dirs we'll be reaching to can be seen.
# NOTE: rclone will sync the local mirror to Proton Drive, so "sync-ing" nothing will lead to everything getting deleted in Proton Drive.
mountpoint -q "$LIBRARY_MOUNT" || { log "ERROR library not mounted"; exit 1; }
mountpoint -q "$BACKUP_MOUNT"  || { log "ERROR backup not mounted";  exit 1; }
[ -f "$LIBRARY/upload/.immich" ]      || { log "ERROR library marker gone"; exit 1; }
[ -f "$BACKUP_MOUNT/.backup-target" ] || { log "ERROR backup marker gone"; exit 1; }

# Don't perform a backup, if immich's DB dumps are stale. Basically, the backed up DB data is useless
# If we don't have its corresponding DB dump data.
[ -n "$(find "$LIBRARY/backups" -name '*.sql.gz' -mmin -2880 -print -quit)" ] \
|| { log "ERROR no fresh DB dump"; exit 1; }

export RESTIC_REPOSITORY="$REPO"
export RESTIC_PASSWORD_COMMAND="pass show restic/repo-pass"

restic unlock 2>/dev/null || true   # clear stale locks from any killed run

# Local Mirror (restic)
log "restic backup start"
restic backup "$LIBRARY" --exclude thumbs --exclude encoded-video >>"$LOG" 2>&1
restic forget --keep-daily 30 --keep-weekly 12 --keep-monthly 12 >>"$LOG" 2>&1
if [ "$(date +%u)" = 7 ]; then log "weekly prune"; restic prune --max-unused 20% >>"$LOG" 2>&1; fi  # Prune old snapshots weekly.

log "local phase done"

# Remote Mirror (rclone)
# NOTE: Syncs to the local mirror (the restic mirror).
#       Additionally, it runs the python script, rclone-sync.py.
log "remote sync start"
if uv run rclone-sync.py --stall-minutes 5 --stats-seconds 30 --budget-hours 20 \
  --transfers 4 --checkers 8 --tpslimit 12 \
  --log-dir "$BACKUP_DIR/watchdog-logs" >>"$LOG" 2>&1; then
  log "remote sync OK"
else
  log "ERROR remote sync failed"; exit 1
fi

# Cleanup
export RCLONE_CONFIG_PASS="$(pass show rclone/config-pass)"
rclone cleanup proton: >>"$LOG" 2>&1 || true
log "DONE"