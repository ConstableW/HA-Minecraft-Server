#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
. "${SCRIPT_DIR}/common.sh"

rotate_backups() {
  local retention_days="${1:-14}"
  local keep_last="${2:-0}"
  mkdir -p "${BACKUP_DIR}"
  if (( retention_days > 0 )); then
    find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'minecraft-*.tar.gz' -mtime "+${retention_days}" -print \
      | while read -r removed; do
          if [[ -e "${removed}.persistent" ]]; then
            continue
          fi
          rm -f "${removed}"
          rm -f "${removed}.json" 2>/dev/null || true
          log "backup" "Removed old backup ${removed}"
        done
  fi

  if (( keep_last > 0 )); then
    find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'minecraft-*.tar.gz' -print \
      | while read -r candidate; do
          [[ -e "${candidate}.persistent" ]] || printf '%s\n' "${candidate}"
        done \
      | sort -r \
      | awk -v keep="${keep_last}" 'NR > keep {print}' \
      | while read -r removed; do
          rm -f "${removed}"
          rm -f "${removed}.json" 2>/dev/null || true
          log "backup" "Removed backup beyond keep_last=${keep_last}: ${removed}"
        done
  fi
}

validate_backup_keep_last() {
  local keep_last="${1:-0}"
  if [[ ! "${keep_last}" =~ ^[0-9]+$ ]]; then
    fail "backup_keep_last must be a number"
  fi
}

validate_backup_retention_days() {
  local retention_days="${1:-14}"
  if [[ ! "${retention_days}" =~ ^[0-9]+$ ]]; then
    fail "backup_retention_days must be a number"
  fi
}

last_backup_marker() {
  printf '%s\n' "${BACKUP_DIR}/.last-successful-backup"
}

backup_cooldown_active() {
  local min_interval_minutes="${BACKUP_MIN_INTERVAL_MINUTES:-30}"
  local marker
  [[ "${min_interval_minutes}" =~ ^[0-9]+$ ]] || fail "backup_min_interval_minutes must be a number"
  (( min_interval_minutes > 0 )) || return 1

  marker="$(last_backup_marker)"
  [[ -s "${marker}" ]] || return 1

  local last now elapsed min_interval_seconds
  last="$(cat "${marker}" 2>/dev/null || printf '0')"
  [[ "${last}" =~ ^[0-9]+$ ]] || return 1
  now="$(date +%s)"
  elapsed=$((now - last))
  min_interval_seconds=$((min_interval_minutes * 60))

  if (( elapsed < min_interval_seconds )); then
    log "backup" "Skipping backup; last successful backup was $((elapsed / 60)) minutes ago and backup_min_interval_minutes=${min_interval_minutes}"
    return 0
  fi
  return 1
}

mark_backup_success() {
  date +%s > "$(last_backup_marker)"
}

sanitize_backup_reason() {
  local reason="${1:-manual}"
  reason="$(printf '%s' "${reason}" | tr -c 'A-Za-z0-9_.-' '-')"
  reason="${reason#-}"
  reason="${reason%-}"
  [[ -n "${reason}" ]] || reason="manual"
  printf '%s\n' "${reason}"
}

backup_server_offline() {
  # The controller owns and waits for its server process. Standalone calls
  # must positively establish that no Java server is running.
  if declare -F server_is_running >/dev/null; then
    ! server_is_running
  else
    local status=0
    command -v pgrep >/dev/null || return 1
    pgrep -x java >/dev/null || status=$?
    [[ "${status}" == 1 ]]
  fi
}

acquire_backup_lock() {
  mkdir -p "${BACKUP_DIR}" || return 1
  if ! mkdir "${BACKUP_DIR}/.operation-lock" 2>/dev/null; then
    log "backup" "Another backup/restore/export is active (or a stale .operation-lock needs inspection)" >&2
    return 1
  fi
}

create_backup() (
  # Subshell keeps cleanup traps local even when called from the controller.
  acquire_backup_lock || return 1
  local resume_saving=false tmp=""
  backup_cleanup() {
    local status=$?
    trap - EXIT
    if [[ "${resume_saving}" == true ]]; then
      rcon_cmd "save-on" || { log "backup" "RCON save-on failed; saving could not be re-enabled" >&2; status=1; }
    fi
    [[ -z "${tmp}" ]] || rm -f "${tmp}"
    rmdir "${BACKUP_DIR}/.operation-lock" || status=1
    exit "${status}"
  }
  trap backup_cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  local reason="${1:-manual}"
  local force="${2:-false}"
  local retention_days="${BACKUP_RETENTION_DAYS:-14}"
  local keep_last="${BACKUP_KEEP_LAST:-10}"
  local timestamp final

  reason="$(sanitize_backup_reason "${reason}")"
  validate_backup_retention_days "${retention_days}"
  validate_backup_keep_last "${keep_last}"
  mkdir -p "${BACKUP_DIR}"

  if [[ "${force}" != "true" ]] && backup_cooldown_active; then
    rotate_backups "${retention_days}" "${keep_last}" || log "backup" "Backup rotation failed"
    return 0
  fi

  timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
  tmp="${BACKUP_DIR}/.minecraft-${timestamp}.${reason}.tar.gz.tmp"
  final="${BACKUP_DIR}/minecraft-${timestamp}.${reason}.tar.gz"

  log "backup" "Creating backup ${final}"
  if ! backup_server_offline; then
    if [[ "${ENABLE_RCON:-FALSE}" != TRUE || "${RCON_MESSAGE_BACKUP_SAVE:-TRUE}" != TRUE || -z "${RCON_PASSWORD:-}" ]]; then
      log "backup" "Cannot create consistent live backup without RCON saving enabled" >&2
      return 1
    fi
    resume_saving=true
    rcon_cmd "save-off" || { log "backup" "RCON save-off failed; backup aborted" >&2; return 1; }
    rcon_cmd "save-all flush" || { log "backup" "RCON save-all failed; backup aborted" >&2; return 1; }
  fi

  if [[ -n "${RUNTIME_WORLD_LEVEL:-}" ]]; then
    sync_world_to_media "${RUNTIME_WORLD_LEVEL}" || { log "backup" "Runtime world sync failed; backup aborted" >&2; return 1; }
  fi

  if tar -C "${MC_DATA_DIR}" \
      --exclude='./backups' \
      --exclude='./logs' \
      --exclude='./restore-conflicts' \
      --exclude='./*.tmp' \
      -czf "${tmp}" .; then
    if [[ "${resume_saving}" == true ]]; then
      rcon_cmd "save-on" || { log "backup" "RCON save-on failed; backup aborted" >&2; return 1; }
      resume_saving=false
    fi
    mv "${tmp}" "${final}" || return 1
    mark_backup_success || return 1
    log "backup" "Backup created"
  else
    rm -f "${tmp}"
    log "backup" "Backup failed" >&2
    return 1
  fi

  rotate_backups "${retention_days}" "${keep_last}" || log "backup" "Backup rotation failed"
)

safe_backup_path() {
  local name="$1"
  name="$(basename "${name}")"
  if [[ ! "${name}" =~ ^minecraft-[A-Za-z0-9T._-]+\.tar\.gz$ ]]; then
    return 1
  fi
  printf '%s/%s\n' "${BACKUP_DIR}" "${name}"
}

validate_backup_archive() {
  # Python is installed in the image. Unlike tar -tv text parsing this handles
  # whitespace, PAX and GNU long names without depending on the tar dialect.
  python3 - "$1" <<'PY'
import sys
import tarfile

try:
    with tarfile.open(sys.argv[1], "r:gz") as archive:
        for member in archive:
            parts = member.name.split("/")
            clean = [p for p in parts if p not in ("", ".")]
            if (member.name.startswith("/") or ".." in parts
                    or not (member.isfile() or member.isdir())
                    or (clean and clean[0] in ("backups", "restore-conflicts"))):
                raise ValueError("unsafe archive member: " + repr(member.name))
except (OSError, tarfile.TarError, ValueError) as error:
    print(str(error), file=sys.stderr)
    sys.exit(1)
PY
}

restore_backup() (
  acquire_backup_lock || return 1
  local source_dir="" snapshot
  restore_cleanup() {
    local status=$?
    trap - EXIT
    if [[ -n "${source_dir}" ]]; then
      rm -f "${source_dir}/archive.tar.gz" || status=1
      rmdir "${source_dir}" || status=1
    fi
    rmdir "${BACKUP_DIR}/.operation-lock" || status=1
    exit "${status}"
  }
  trap restore_cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  backup_server_offline || { log "backup" "Restore requires a stopped server" >&2; return 1; }
  local name="$1"
  local backup tmp restore_guard
  backup="$(safe_backup_path "${name}")" || {
    log "backup" "Invalid backup name: ${name}"
    return 1
  }
  if [[ ! -f "${backup}" ]]; then
    log "backup" "Backup not found: ${name}"
    return 1
  fi

  log "backup" "Restoring backup ${backup}"
  # Validate and extract the same private bytes, never reopen the public source.
  # Keep the snapshot outside media replacement and inaccessible to other users.
  umask 077
  source_dir="$(mktemp -d "${BACKUP_DIR}/.restore-source-XXXXXXXX")" || return 1
  snapshot="${source_dir}/archive.tar.gz"
  cp "${backup}" "${snapshot}" || { log "backup" "Backup archive could not be copied: ${name}" >&2; return 1; }
  if validate_backup_archive "${snapshot}"; then
    :
  else
    log "backup" "Backup archive contains unsafe paths: ${name}"
    return 1
  fi
  mkdir -p "${MC_DATA_DIR}/restore-conflicts" || return 1
  tmp="$(mktemp -d "${MC_DATA_DIR}/restore-conflicts/.restore-XXXXXXXX")" || return 1
  if ! tar -C "${tmp}" -xzf "${snapshot}"; then
    rm -rf "${tmp}"
    log "backup" "Backup archive could not be extracted: ${name}"
    return 1
  fi
  restore_guard="$(find "${tmp}" -maxdepth 1 -mindepth 1 -print -quit)"
  if [[ -z "${restore_guard}" ]]; then
    rm -rf "${tmp}"
    log "backup" "Backup archive is empty: ${name}"
    return 1
  fi

  # Invalidate every runtime world before changing media, also on partial failure.
  printf '%s\n' "${tmp##*/}" > "${BACKUP_DIR}/.restore-generation.tmp" || return 1
  mv "${BACKUP_DIR}/.restore-generation.tmp" "${BACKUP_DIR}/.restore-generation" || return 1
  find "${MC_DATA_DIR}" -mindepth 1 -maxdepth 1 \
    ! -name 'backups' \
    ! -name 'restore-conflicts' \
    -exec rm -rf {} + || return 1
  local entry
  shopt -s dotglob nullglob
  for entry in "${tmp}"/*; do
    mv "${entry}" "${MC_DATA_DIR}/" || return 1
  done
  rmdir "${tmp}" 2>/dev/null || true
  log "backup" "Restore completed from ${name}"
)

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  case "${1:-backup}" in
    restore)
      restore_backup "${2:-}"
      ;;
    *)
      create_backup "${1:-manual}"
      ;;
  esac
fi
