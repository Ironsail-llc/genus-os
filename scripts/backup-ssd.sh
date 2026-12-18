#!/bin/bash
# Robothor full system backup to LUKS-encrypted external SSD
# Daily at 4:30 AM via cron
# First run: ~24 GB. Subsequent: incremental (rsync).

set -euo pipefail

# ── PATH: fixed, and NOT inherited ───────────────────────────────────────────
# The unit that starts this loads EnvironmentFile=, and the instance file there
# carries the OPERATOR's PATH: user-writable directories first (~/.local/bin,
# ~/.npm-global/bin) and no /usr/sbin or /sbin at all. Both halves are bugs for
# something running as root — it must not execute a user-writable binary, and
# dmsetup, cryptsetup, fsck.ext4, smartctl and runuser all live in /usr/sbin,
# where "not found" reaches a script that reads output as an empty ANSWER
# rather than as an error (2026-09-02, scripts/backup-volume-guard.sh).
#
# So the PATH is SET, not extended, and it is the same line in every root
# script. ROBOTHOR_EXTRA_PATH is a TEST-ONLY leading directory, where the suites
# put their stub binaries — it is never set in a unit or in
# /etc/robothor/robothor.env. Anything from the workspace venv is called by
# absolute path (SCRIPT_DIR), never found on PATH.
# See infra/systemd/README.md.
export PATH="${ROBOTHOR_EXTRA_PATH:+$ROBOTHOR_EXTRA_PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# ── The tools this script cannot work without ────────────────────────────────
# Every one of these is read for its OUTPUT: a missing df makes the free
# space unparseable, a missing find silently prunes nothing. gzip is the
# dump itself.
require_tools() {
    local tool missing=0
    for tool in "$@"; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            echo "backup-ssd: required tool not found on PATH: ${tool}" >&2
            missing=1
        fi
    done
    if [ "$missing" = 1 ]; then
        echo "backup-ssd: PATH=${PATH}" >&2
        exit 1
    fi
}
require_tools df du find gzip

# The destination and the log are overridable so this script can be driven
# under test. The defaults are the production values and are unchanged: without
# a seam the only way to test that the volume probe actually gates the backup is
# to run the real backup at the real encrypted volume.
SSD_MOUNT="${ROBOTHOR_BACKUP_MOUNT:-/mnt/robothor-backup}"
BACKUP_ROOT="$SSD_MOUNT/robothor"
# The NVMe spool: where a dump is actually born.
#
# Until 2026-12-12 the encrypted USB volume was the ONLY place a nightly dump
# existed, and the volume probe gated the whole script. A bus drop therefore did
# not merely lose the copy -- it lost the DUMP, because pg_dump sat below the
# gate and never ran. Nine drops in the eight days to 2026-12-12, and the
# dump-tier RPO grew on every one that landed near 04:30. We kept the 12th only
# because the drops kept happening at midday. That is luck, not design.
#
# The dump now lands here, on the root NVMe, before anything touches USB. The
# USB becomes a MIRROR of the spool and the offsite reads the spool, so the
# thing that can fall off a bus is off the critical path for both. Still three
# copies (spool / USB / offsite) -- but the flaky one is now the one nobody
# depends on. Overridable so the spool tier can be driven under test.
SPOOL_ROOT="${ROBOTHOR_BACKUP_SPOOL:-/var/lib/robothor/backup-spool}"
SPOOL_DB="$SPOOL_ROOT/db"
# The spool is the authoritative local generation, so it keeps more than one
# day: if the USB is down for a week the offsite still has something to push
# and there is still a local file to restore from.
SPOOL_KEEP_DAYS="${ROBOTHOR_SPOOL_KEEP_DAYS:-7}"
DATE=$(date +%Y%m%d)
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')
# Default outside the checkout: written inside it, this log was one `git add -A`
# away from being committed, and no logrotate glob covered it. /var/log/robothor
# is the directory infra/logrotate/robothor.conf rotates.
#
# But the log is used by a bare `>>` under `set -euo pipefail`, so on an
# instance where that directory is absent or unwritable the FIRST log line
# kills the script — before the volume probe, before the free-space guard,
# before anything. A log destination must never be able to cancel the backup.
# Same pattern as scripts/backup-offsite.sh: create it, prove the file is
# writable, otherwise fall back to the old in-tree path and say so on stderr.
_log_dir="${ROBOTHOR_LOG_DIR:-/var/log/robothor}"
_default_log="${_log_dir}/backup.log"
if [[ -z "${ROBOTHOR_BACKUP_LOG:-}" ]] \
   && ! { mkdir -p "$_log_dir" 2>/dev/null && touch "$_default_log" 2>/dev/null; }; then
    _default_log="${ROBOTHOR_WORKSPACE:-${HOME:-/tmp}/robothor}/scripts/backup.log"
    echo "backup-ssd: ${_log_dir} is not writable — logging to ${_default_log}" >&2
    mkdir -p "$(dirname "$_default_log")" 2>/dev/null || true
fi
LOG="${ROBOTHOR_BACKUP_LOG:-$_default_log}"
MANIFEST="$BACKUP_ROOT/backup-manifest.txt"
MIN_FREE_GB=10

SCRIPT_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
VOLUME_CHECK="${ROBOTHOR_VOLUME_CHECK:-$SCRIPT_DIR/backup-volume-check.sh}"

# Last-good markers: a freshness guard needs to know when this last WORKED,
# not only whether the most recent run failed. See scripts/backup-state.sh.
# shellcheck source=scripts/backup-state.sh
source "$SCRIPT_DIR/backup-state.sh"

log() { echo "[$TIMESTAMP] $1" >> "$LOG"; }

# ── Pre-flight checks ───────────────────────────────────────────

# Is the SSD actually usable? This used to be `mountpoint -q`, which is a
# stat() check — and stat() keeps succeeding on the `emergency_ro` volume the
# USB drive leaves behind when it drops off the bus (2026-08-27). The backup
# then "passed" its guard, ran, wrote nothing, and failed.
# backup-volume-check.sh does a real readdir and a real write.
#
# This probe used to ALSO run as ExecCondition= on robothor-backup-local.service,
# which made the unit SKIP outright on a down volume -- and a skipped unit runs no
# dump and fires no OnFailure=. That was half the loss. It lives only here now, so
# a dead volume degrades to spool-only instead of skipping, and the guarantee holds
# however the script is invoked -- including by hand.
# A failed probe no longer aborts the run. That `exit 1` is precisely how a bus
# drop turned into a lost dump: pg_dump sat below it and never ran. The dump now
# goes to the NVMe spool first, so a dead volume costs the mirror and nothing
# else. It still exits 1 when BOTH tiers fail, just below -- "no local copy
# anywhere" is the failure this guard exists to catch, and it stays loud.
VOLUME_OK=1
if [[ ! -x "$VOLUME_CHECK" ]]; then
    log "ERROR: volume probe not found at $VOLUME_CHECK"
    VOLUME_OK=0
elif ! "$VOLUME_CHECK" --rw "$SSD_MOUNT" >> "$LOG" 2>&1; then
    log "WARN: backup volume at $SSD_MOUNT is not usable -- continuing on the NVMe spool alone"
    VOLUME_OK=0
fi

# The dump is the first thing this script does, and it does not care about the
# USB. Written to the spool, verified, then renamed into place.
mkdir -p "$SPOOL_DB"
SPOOL_OK=1
# One database today, a list tomorrow: the loop is the shape the extra
# database will be added to, not a quoting mistake.
# shellcheck disable=SC2043
for db in robothor_memory; do
    SPOOL_FILE="$SPOOL_DB/${db}-${DATE}.sql.gz"
    if [ -f "$SPOOL_FILE" ]; then
        log "  DB dump: $db -- spool copy exists for today, skipping"
        continue
    fi
    # Write-then-rename: a dump killed by a full spool or a SIGTERM leaves a
    # .part behind, never a truncated .sql.gz that a restore would trust.
    if pg_dump "$db" 2>> "$LOG" | gzip > "$SPOOL_FILE.part" 2>> "$LOG"; then
        if gzip -t "$SPOOL_FILE.part" 2>> "$LOG"; then
            mv "$SPOOL_FILE.part" "$SPOOL_FILE"
            log "  DB dump: $db ($(du -sh "$SPOOL_FILE" | cut -f1)) -> spool"
        else
            rm -f "$SPOOL_FILE.part"
            SPOOL_OK=0
            log "ERROR: spool dump for $db failed gzip -t -- NOT kept"
        fi
    else
        rm -f "$SPOOL_FILE.part"
        SPOOL_OK=0
        log "ERROR: pg_dump/gzip failed for $db"
    fi
done

# The one case that must still be loud: nothing, anywhere, took the dump.
if [ "$SPOOL_OK" -eq 0 ] && [ "$VOLUME_OK" -eq 0 ]; then
    log "ERROR: neither the NVMe spool nor the backup volume could take a dump -- backup FAILED"
    exit 1
fi

find "$SPOOL_DB" -name "*.sql.gz" -mtime +"$SPOOL_KEEP_DAYS" -delete 2>> "$LOG"

# Everything below writes under $BACKUP_ROOT, i.e. onto the USB. With the volume
# down there is nothing left here that can succeed, so stop and call it what it
# is: the dump is safe, the mirror is not. Exit 0 on purpose -- the volume guard
# pages a drop loudly and separately, and paging twice for one drop is how a
# page stops being read.
if [ "$VOLUME_OK" -eq 0 ]; then
    log "Backup volume unavailable -- spool dump kept, USB mirror skipped this run."
    backup_state_mark last-local-dump "$(basename "${SPOOL_FILE:-none}")"
    backup_state_mark usb-mirror "skipped: volume rejected"
    exit 0
fi

# Check minimum free space (10 GB)
# df on a vanished mount would kill this under set -e, so it only runs when the
# probe said the volume is there.
AVAIL_GB=0
if [ "$VOLUME_OK" -eq 1 ]; then
    AVAIL_KB=$(df --output=avail "$SSD_MOUNT" | tail -1 | tr -d ' ')
    AVAIL_GB=$((AVAIL_KB / 1048576))
    if [ "$AVAIL_GB" -lt "$MIN_FREE_GB" ]; then
        log "ERROR: Only ${AVAIL_GB}GB free on SSD (need ${MIN_FREE_GB}GB) -- USB mirror skipped"
        VOLUME_OK=0
    fi
fi
if [ "$VOLUME_OK" -eq 0 ]; then
    log "Backup volume unusable -- spool dump kept, USB mirror skipped this run."
    backup_state_mark last-local-dump "$(basename "${SPOOL_FILE:-none}")"
    backup_state_mark usb-mirror "skipped: volume rejected"
    exit 0
fi

mkdir -p "$BACKUP_ROOT/latest" "$BACKUP_ROOT/db" "$BACKUP_ROOT/docker-volumes" "$BACKUP_ROOT/ollama" "$BACKUP_ROOT/docker-images"

log "Starting daily backup... (${AVAIL_GB}GB free on SSD)"

# ── Rsync excludes ───────────────────────────────────────────────

EXCLUDES=(
    --exclude='venv/'
    --exclude='.git/'
    --exclude='node_modules/'
    --exclude='__pycache__/'
    --exclude='.mypy_cache/'
    --exclude='*.pyc'
    --exclude='.pytest_cache/'
    --exclude='.next/'
)

# ── Project directories ─────────────────────────────────────────

# robothor root (brain/ is now in-repo, no longer a separate directory)
rsync -a --delete "${EXCLUDES[@]}" \
    --exclude='tunnel' \
    "$HOME/robothor/" "$BACKUP_ROOT/latest/robothor/" 2>> "$LOG"

# ── Hidden config directories ───────────────────────────────────

rsync -a --delete "$HOME/.config/robothor/" "$BACKUP_ROOT/latest/config-robothor/" 2>> "$LOG"  # includes garmin_tokens/
rsync -a --delete "$HOME/.cloudflared/" "$BACKUP_ROOT/latest/cloudflared/" 2>> "$LOG"

# ── System service files ────────────────────────────────────────

mkdir -p "$BACKUP_ROOT/latest/systemd-services"
sudo cp /etc/systemd/system/robothor-*.service "$BACKUP_ROOT/latest/systemd-services/" 2>> "$LOG"
sudo cp /etc/systemd/system/mediamtx-webcam.service "$BACKUP_ROOT/latest/systemd-services/" 2>> "$LOG" || true

# ── Credentials ─────────────────────────────────────────────────

mkdir -p "$BACKUP_ROOT/latest/credentials"
cp "$HOME/.bashrc" "$BACKUP_ROOT/latest/credentials/bashrc" 2>> "$LOG"
if [ -f "$HOME/robothor/crm/.env" ]; then
    cp "$HOME/robothor/crm/.env" "$BACKUP_ROOT/latest/credentials/crm-env" 2>> "$LOG"
fi
# SOPS+age secrets (encrypted file + private key)
if [ -d /etc/robothor ]; then
    sudo cp /etc/robothor/age.key "$BACKUP_ROOT/latest/credentials/age.key" 2>> "$LOG" || true
    sudo cp /etc/robothor/secrets.enc.json "$BACKUP_ROOT/latest/credentials/secrets.enc.json" 2>> "$LOG" || true
    # robothor.env is the instance's entire operational posture — every flag the
    # engine reads at boot, including ROBOTHOR_LAST_RESORT_MODEL, which is the
    # only reason the fleet keeps answering when the cloud provider is capped.
    # It lives outside $HOME, so the repo rsync above never saw it: this backup
    # covered the KEYS to the instance and not the instance's CONFIGURATION,
    # and a rebuild would have come back silently mis-postured: guardrails off,
    # offline tier unset, contracts disabled.
    sudo cp /etc/robothor/robothor.env "$BACKUP_ROOT/latest/credentials/robothor.env" 2>> "$LOG" || true
fi

# ── PostgreSQL dumps (30-day retention) ─────────────────────────

# One database today, a list tomorrow: the loop is the shape the extra
# database will be added to, not a quoting mistake.
# shellcheck disable=SC2043
# The dump is already safe on the spool; this only COPIES it. Copy rather than
# re-dump is the whole point: a bus drop can no longer lose a generation, only
# delay its second copy. A failure here is a WARN, not an error -- the spool
# holds the authoritative file and the offsite reads from there.
# shellcheck disable=SC2043
for db in robothor_memory; do
    SPOOL_FILE="$SPOOL_DB/${db}-${DATE}.sql.gz"
    DUMP_FILE="$BACKUP_ROOT/db/${db}-${DATE}.sql.gz"
    if [ -f "$DUMP_FILE" ]; then
        log "  DB mirror: $db -- already on the volume for today"
    elif [ -f "$SPOOL_FILE" ]; then
        if cp "$SPOOL_FILE" "$DUMP_FILE.part" 2>> "$LOG" && mv "$DUMP_FILE.part" "$DUMP_FILE" 2>> "$LOG"; then
            log "  DB mirror: $db -> volume ($(du -sh "$DUMP_FILE" | cut -f1))"
        else
            rm -f "$DUMP_FILE.part"
            log "WARN: DB mirror failed for $db -- spool copy is intact"
        fi
    else
        log "  DB mirror: $db -- no spool dump to copy (the dump itself failed)"
    fi
done

# Retention: delete dumps older than 30 days
find "$BACKUP_ROOT/db" -name "*.sql.gz" -mtime +30 -delete 2>> "$LOG"

# ── Docker volumes ──────────────────────────────────────────────

# (Docker volume backups removed — no persistent volumes needing backup)

# ── Ollama models ────────────────────────────────────────────────

OLLAMA_DIR="/usr/share/ollama/.ollama/models"
if [ -d "$OLLAMA_DIR" ]; then
    sudo rsync -a --delete "$OLLAMA_DIR/" "$BACKUP_ROOT/ollama/" 2>> "$LOG"
    log "  Ollama models: $(sudo du -sh "$OLLAMA_DIR" | cut -f1)"
fi

# ── Docker images (saved as tarballs) ───────────────────────────

# (Docker image backups removed — no custom images needing backup)

# ── Manifests ────────────────────────────────────────────────────

crontab -l > "$BACKUP_ROOT/latest/crontab.bak" 2>> "$LOG"
ollama list > "$BACKUP_ROOT/latest/ollama-models.txt" 2>> "$LOG"

# ── Verification manifest ───────────────────────────────────────

# ── Docker volumes ───────────────────────────────────────────────
# Until 2026-08-27 this directory was created and left empty while the manifest
# printed a HARDCODED `echo "  (none)"` -- so 4.3GB across 8 named volumes
# (Impetus One's Postgres, uptime-kuma's config, kokoro's models,
# programmatic-resources' pgdata) had NO backup at all, and the report stated
# that as if there were nothing to protect. A manifest that prints a constant is
# worse than one with a missing section.
#
# Runs BEFORE the manifest block below, which reads the .manifest it writes.
backup_docker_volumes() {
    local out="$BACKUP_ROOT/docker-volumes"
    local man="$out/.manifest"
    : > "$man"

    # `command -v docker` only proves the BINARY exists. This service runs as a
    # user deliberately not in the docker group, so the daemon socket needs
    # sudo. The first version checked the binary, got permission denied from the
    # daemon, and silently wrote an empty manifest. Probe the real capability.
    local DOCKER="docker"
    if ! docker volume ls >/dev/null 2>&1; then
        if sudo -n docker volume ls >/dev/null 2>&1; then
            DOCKER="sudo -n docker"
        else
            echo "  ERROR: cannot reach the docker daemon (tried direct and sudo -n)" >> "$man"
            log "ERROR: docker volumes NOT backed up -- no daemon access"
            return 1
        fi
    fi

    local count=0 failed=0
    while read -r vol; do
        [ -n "$vol" ] || continue
        # Anonymous volumes are 64 hex chars and docker recreates them.
        if printf '%s' "$vol" | grep -qE '^[0-9a-f]{64}$'; then continue; fi
        if $DOCKER run --rm -v "$vol":/src:ro -v "$out":/dst alpine:latest \
             tar czf "/dst/${vol}.tar.gz" -C /src . 2>/dev/null; then
            echo "  $vol: $(du -h "$out/${vol}.tar.gz" 2>/dev/null | cut -f1)" >> "$man"
            count=$((count + 1))
        else
            echo "  $vol: FAILED" >> "$man"
            failed=$((failed + 1))
        fi
    done < <($DOCKER volume ls --format '{{.Name}}')

    log "Docker volumes: $count backed up, $failed failed"
    [ "$failed" -eq 0 ]
}
backup_docker_volumes || log "WARNING: docker volume backup incomplete"

{
    echo "# Robothor Backup Manifest — $TIMESTAMP"
    echo ""
    echo "## Disk Usage"
    du -sh "$BACKUP_ROOT/latest"/* "$BACKUP_ROOT/db" "$BACKUP_ROOT/docker-volumes" "$BACKUP_ROOT/ollama" "$BACKUP_ROOT/docker-images" 2>/dev/null | sort -rh
    echo ""
    echo "## Database Dumps (today)"
    # One database today, a list tomorrow — see above.
    # shellcheck disable=SC2043
    for db in robothor_memory; do
        DUMP_FILE="$BACKUP_ROOT/db/${db}-${DATE}.sql.gz"
        if [ -f "$DUMP_FILE" ]; then
            SIZE=$(du -sh "$DUMP_FILE" | cut -f1)
            MD5=$(md5sum "$DUMP_FILE" | cut -d' ' -f1)
            echo "  $db: $SIZE (md5: $MD5)"
        fi
    done
    echo ""
    echo "## Docker Volumes"
    if [ -s "$BACKUP_ROOT/docker-volumes/.manifest" ]; then
        cat "$BACKUP_ROOT/docker-volumes/.manifest"
    else
        echo "  (none backed up)"
    fi
    echo ""
    echo "## SSD Space"
    df -h "$SSD_MOUNT" | tail -1
} > "$MANIFEST"

TOTAL_SIZE=$(du -sh "$BACKUP_ROOT" | cut -f1)
log "Backup complete. ${TOTAL_SIZE} total on SSD."

# The identifier is the dump this run left behind, so a freshness page can
# name the generation it is talking about.
backup_state_mark last-local-dump "$(basename "${DUMP_FILE:-${SPOOL_FILE:-none}}")"

