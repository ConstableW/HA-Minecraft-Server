#!/usr/bin/env bash
set -Eeuo pipefail

OPTIONS_FILE="${OPTIONS_FILE:-/data/options.json}"
SUPERVISOR_OPTIONS_FILE="${SUPERVISOR_OPTIONS_FILE:-/data/options.json}"
MC_DATA_DIR="${MC_DATA_DIR:-/media/minecraft-java}"
export RUNTIME_DATA_DIR="${RUNTIME_DATA_DIR:-/data}"
RUNTIME_CONFIG_DIR="${RUNTIME_CONFIG_DIR:-/ha-addon-config}"
PERSISTENT_OPTIONS_YAML="${PERSISTENT_OPTIONS_YAML:-${MC_DATA_DIR}/addon-options.yaml}"
RUNTIME_OPTIONS_YAML="${RUNTIME_OPTIONS_YAML:-${RUNTIME_CONFIG_DIR}/options.yaml}"
DASHBOARD_COMMAND_YAML="${DASHBOARD_COMMAND_YAML:-${MC_DATA_DIR}/dashboard-command.yaml}"
EFFECTIVE_OPTIONS_FILE="${EFFECTIVE_OPTIONS_FILE:-/tmp/ha-minecraft-options.json}"
BACKUP_DIR="${BACKUP_DIR:-${MC_DATA_DIR}/backups}"
LEGACY_DIRS=("/data/minecraft" "/data" "/hassio_data/minecraft" "/hassio_data")
MC_UID="${MC_UID:-1000}"
MC_GID="${MC_GID:-1000}"

log() {
  printf '[%s] %s\n' "$1" "$2"
}

fail() {
  log "error" "$1" >&2
  exit 1
}

prepare_options_file() {
  local mode
  mkdir -p "${MC_DATA_DIR}" "${RUNTIME_CONFIG_DIR}"
  seed_persistent_options_from_runtime_copy

  if ! mode="$(python3 /usr/local/lib/ha-minecraft/options_config.py \
      "${SUPERVISOR_OPTIONS_FILE}" \
      "${PERSISTENT_OPTIONS_YAML}" \
      "${EFFECTIVE_OPTIONS_FILE}" \
      load-persistent)"; then
    fail "Failed to load persistent add-on config from ${PERSISTENT_OPTIONS_YAML}"
  fi

  OPTIONS_FILE="${EFFECTIVE_OPTIONS_FILE}"
  if [[ "${mode}" == "seeded" ]]; then
    log "init" "Created persistent add-on config at ${PERSISTENT_OPTIONS_YAML}"
  else
    log "init" "Using persistent add-on config: ${PERSISTENT_OPTIONS_YAML}"
  fi

  mirror_runtime_options_copy
  apply_dashboard_command
  reconcile_world_options
  mirror_runtime_options_copy
  restore_supervisor_options || log "init" "Could not mirror persistent config back to Home Assistant UI"
  export OPTIONS_FILE
}

seed_persistent_options_from_runtime_copy() {
  if [[ ! -e "${PERSISTENT_OPTIONS_YAML}" && -r "${RUNTIME_OPTIONS_YAML}" ]]; then
    cp "${RUNTIME_OPTIONS_YAML}" "${PERSISTENT_OPTIONS_YAML}"
    log "init" "Imported existing add-on config from ${RUNTIME_OPTIONS_YAML} to ${PERSISTENT_OPTIONS_YAML}"
  fi
}

mirror_runtime_options_copy() {
  [[ -r "${PERSISTENT_OPTIONS_YAML}" ]] || return 0
  mkdir -p "${RUNTIME_CONFIG_DIR}"
  cp "${PERSISTENT_OPTIONS_YAML}" "${RUNTIME_OPTIONS_YAML}" || true
}

apply_dashboard_command() {
  local mode
  [[ -r "${DASHBOARD_COMMAND_YAML}" ]] || return 0

  if ! mode="$(python3 /usr/local/lib/ha-minecraft/options_config.py \
      "${OPTIONS_FILE}" \
      "${PERSISTENT_OPTIONS_YAML}" \
      "${EFFECTIVE_OPTIONS_FILE}" \
      apply-dashboard-command \
      "${DASHBOARD_COMMAND_YAML}")"; then
    fail "Failed to apply dashboard command from ${DASHBOARD_COMMAND_YAML}"
  fi

  if [[ "${mode}" == "command-applied" ]]; then
    OPTIONS_FILE="${EFFECTIVE_OPTIONS_FILE}"
    restore_supervisor_options || log "init" "Could not write dashboard command back to Home Assistant UI"
    log "init" "Applied dashboard command from ${DASHBOARD_COMMAND_YAML}"
  fi
}

reconcile_world_options() {
  local result mode
  if ! result="$(world_manager_command \
      reconcile \
      --options-file "${PERSISTENT_OPTIONS_YAML}" \
      --data-dir "${MC_DATA_DIR}")"; then
    fail "Failed to reconcile dynamic worlds in ${PERSISTENT_OPTIONS_YAML}"
  fi
  if [[ "${result}" == *'"migrated": true'* ]]; then
    log "init" "Migrated legacy world slots into dynamic world list"
  fi
  if ! mode="$(python3 /usr/local/lib/ha-minecraft/options_config.py \
      "${SUPERVISOR_OPTIONS_FILE}" \
      "${PERSISTENT_OPTIONS_YAML}" \
      "${EFFECTIVE_OPTIONS_FILE}" \
      load-persistent)"; then
    fail "Failed to reload reconciled world options"
  fi
  OPTIONS_FILE="${EFFECTIVE_OPTIONS_FILE}"
}

restore_supervisor_options() {
  local token="${SUPERVISOR_TOKEN:-${HASSIO_TOKEN:-}}"
  local body="/tmp/ha-minecraft-supervisor-options.json"
  local slug="${ADDON_SLUG:-${HOSTNAME:-}}"
  local endpoints=()
  local endpoint
  [[ -n "${token}" ]] || return 1
  [[ -r "${EFFECTIVE_OPTIONS_FILE}" ]] || return 1

  jq -c '{options: .}' "${EFFECTIVE_OPTIONS_FILE}" > "${body}"

  endpoints+=("http://supervisor/addons/self/options")
  [[ -n "${slug}" ]] && endpoints+=("http://supervisor/addons/${slug}/options")
  endpoints+=("http://supervisor/addons/local_minecraft_java/options")
  endpoints+=("http://supervisor/addons/minecraft_java/options")

  for endpoint in "${endpoints[@]}"; do
    if curl -fsS \
        -X POST \
        -H "Authorization: Bearer ${token}" \
        -H "Content-Type: application/json" \
        --data-binary "@${body}" \
        "${endpoint}" >/tmp/ha-minecraft-supervisor-options-response.json 2>/tmp/ha-minecraft-supervisor-options-error.log; then
      log "init" "Mirrored persistent config back to Home Assistant UI via ${endpoint}"
      return 0
    fi
  done

  log "init" "Supervisor options update failed; last curl error: $(cat /tmp/ha-minecraft-supervisor-options-error.log 2>/dev/null || true)"
  return 1
}

opt() {
  local key="$1"
  local default="${2-}"
  if [[ -r "${OPTIONS_FILE}" ]]; then
    jq -r --arg key "${key}" --arg default "${default}" 'if .[$key] == null then $default else .[$key] end' "${OPTIONS_FILE}"
  else
    printf '%s\n' "${default}"
  fi
}

bool_opt() {
  local key="$1"
  local default="$2"
  local value
  value="$(opt "${key}" "${default}")" || return 1
  case "${value,,}" in
    true) printf 'TRUE\n' ;;
    false) printf 'FALSE\n' ;;
    *) fail "Invalid boolean value for ${key}" ;;
  esac
}

memory_to_mib() {
  local value="$1"
  if [[ ! "${value}" =~ ^([0-9]+)([GgMm])$ ]]; then
    return 1
  fi

  local amount="${BASH_REMATCH[1]}"
  local unit="${BASH_REMATCH[2],,}"
  if [[ "${unit}" == "g" ]]; then
    printf '%s\n' "$((amount * 1024))"
  else
    printf '%s\n' "${amount}"
  fi
}

validate_memory_pair() {
  local initial="$1"
  local maximum="$2"
  local initial_mib maximum_mib

  initial_mib="$(memory_to_mib "${initial}")" || fail "memory_initial must look like 2G or 4096M"
  maximum_mib="$(memory_to_mib "${maximum}")" || fail "memory_max must look like 6G or 6144M"

  if (( initial_mib <= 0 || maximum_mib <= 0 )); then
    fail "Memory values must be greater than zero"
  fi
  if (( initial_mib > maximum_mib )); then
    fail "memory_initial must not be greater than memory_max"
  fi
}

ensure_rcon_password() {
  local enabled="$1"
  local password="$2"
  if [[ "${enabled}" == "TRUE" && -z "${password}" ]]; then
    fail "rcon_password must not be empty when enable_rcon is true"
  fi
}

prepare_data_dir() {
  log "init" "Minecraft data directory: ${MC_DATA_DIR}"
  mkdir -p "${MC_DATA_DIR}" "${BACKUP_DIR}" "${MC_DATA_DIR}/plugins" "${MC_DATA_DIR}/mods" "${MC_DATA_DIR}/logs"
  chmod 775 "${MC_DATA_DIR}" "${BACKUP_DIR}" || true
}

quarantine_homeassistant_config_leak() {
  local config_dir="${MC_DATA_DIR}/config"
  [[ -d "${config_dir}" ]] || return 0

  if [[ -e "${config_dir}/.HA_VERSION" || -e "${config_dir}/configuration.yaml" || -d "${config_dir}/custom_components" ]]; then
    local quarantine_dir="${MC_DATA_DIR}/migration-conflicts/homeassistant-config-$(date -u +%Y%m%dT%H%M%SZ)"
    log "init" "Home Assistant config files were found in Minecraft config storage; moving them to ${quarantine_dir}"
    mkdir -p "$(dirname "${quarantine_dir}")"
    mv "${config_dir}" "${quarantine_dir}"
    mkdir -p "${config_dir}"
  fi
}

link_data_dir_entry() {
  local name="$1"
  local kind="$2"
  local source="/data/${name}"
  local target="${MC_DATA_DIR}/${name}"

  if [[ -L "${source}" ]]; then
    local current_target
    current_target="$(readlink "${source}")"
    if [[ "${current_target}" == "${target}" ]]; then
      return 0
    fi
    log "init" "Updating /data/${name} link from ${current_target} to ${target}"
    rm -f "${source}"
  fi

  if [[ -e "${source}" && ! -e "${target}" ]]; then
    log "init" "Moving /data/${name} to media storage"
    mv "${source}" "${target}"
  elif [[ -e "${source}" ]]; then
    local conflict_dir="${MC_DATA_DIR}/migration-conflicts/$(date -u +%Y%m%dT%H%M%SZ)"
    log "init" "Moving conflicting /data/${name} aside; media storage is authoritative"
    mkdir -p "${conflict_dir}"
    mv "${source}" "${conflict_dir}/${name}"
  fi

  if [[ "${kind}" == "dir" ]]; then
    mkdir -p "${target}"
  else
    mkdir -p "$(dirname "${target}")"
  fi

  ln -s "${target}" "${source}"
}

stage_paper_legacy_dimension() {
  local name="$1"
  local source="/data/${name}"
  local target="${MC_DATA_DIR}/${name}"

  [[ -d "${target}" ]] || return 0

  if [[ -L "${source}" ]]; then
    rm -f "${source}"
  elif [[ -e "${source}" ]]; then
    return 0
  fi

  log "init" "Staging legacy Paper/Purpur dimension ${name} as runtime copy for one-time migration"
  copy_dir_contents "${target}" "${source}"
}

quarantine_migrated_paper_legacy_dimensions() {
  local level_name="$1"
  local name target quarantine_dir

  for name in "${level_name}_nether" "${level_name}_the_end"; do
    target="${MC_DATA_DIR}/${name}"
    [[ -d "${target}" ]] || continue
    [[ ! -e "/data/${name}" ]] || continue

    quarantine_dir="${MC_DATA_DIR}/migration-conflicts/paper-legacy-dimensions-$(date -u +%Y%m%dT%H%M%SZ)"
    log "init" "Paper/Purpur migrated ${name}; moving legacy media copy to ${quarantine_dir}/${name}"
    mkdir -p "${quarantine_dir}"
    mv "${target}" "${quarantine_dir}/${name}"
  done
}

world_has_level_data() {
  local dir="$1"
  [[ -f "${dir}/level.dat" ]]
}

media_world_candidates() {
  find "${MC_DATA_DIR}" -mindepth 2 -maxdepth 3 -type f -name level.dat -print 2>/dev/null \
    | while read -r level_file; do
        local rel
        rel="${level_file#${MC_DATA_DIR}/}"
        case "${rel}" in
          backups/*|cache/*|config/*|crash-reports/*|libraries/*|logs/*|migration-conflicts/*|mods/*|plugins/*|versions/*)
            continue
            ;;
        esac
        printf '%s\n' "${rel%/level.dat}"
      done
}

canonical_media_world_name() {
  local wanted="$1"
  local wanted_lower="${wanted,,}"
  local candidate

  if world_has_level_data "${MC_DATA_DIR}/${wanted}"; then
    printf '%s\n' "${wanted}"
    return 0
  fi

  while IFS= read -r candidate; do
    if [[ "${candidate,,}" == "${wanted_lower}" ]]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done < <(media_world_candidates)

  return 1
}

validate_world_selection() {
  local level_name="$1"
  local allow_create="${2:-FALSE}"
  local configured_world="${MC_DATA_DIR}/${level_name}"
  local runtime_world="${RUNTIME_DATA_DIR}/${level_name}"
  local candidates

  # Normal/autostart must reject the same media aliases as explicit activation.
  validate_world_storage_paths "${level_name}" || return 1

  if world_has_level_data "${configured_world}"; then
    log "init" "Existing world detected: ${configured_world}"
    return 0
  fi

  if runtime_world_is_current "${level_name}" && [[ ! -L "${runtime_world}" ]] && world_has_level_data "${runtime_world}"; then
    log "init" "Runtime world found for ${level_name}; moving it into media storage"
    mkdir -p "${MC_DATA_DIR}"
    mv "${runtime_world}" "${configured_world}"
    return 0
  fi

  local canonical_name
  if canonical_name="$(canonical_media_world_name "${level_name}")"; then
    fail "World name '${level_name}' differs only by case from existing world '${canonical_name}'. Use '${canonical_name}' in the add-on options."
  fi

  mapfile -t candidates < <(media_world_candidates)
  if (( ${#candidates[@]} > 0 )); then
    if [[ "${allow_create}" == "TRUE" ]]; then
      log "init" "No existing world named ${level_name}; Minecraft will create it. Existing worlds: ${candidates[*]}"
      return 0
    fi
    log "error" "Configured level_name '${level_name}' has no level.dat in ${configured_world}" >&2
    log "error" "Existing media world candidates: ${candidates[*]}" >&2
    fail "Set level_name to an existing world name, enable allow_create_worlds, or copy/restore the wanted world to ${configured_world}"
  fi

  log "init" "No existing world named ${level_name}; Minecraft will create it"
}

validate_world_storage_paths() {
  local part
  if [[ -e "${RUNTIME_DATA_DIR}/.ha-world-trash-journal.json" ]]; then
    log "error" "Open trash transaction; recover under world lock before start: ${RUNTIME_DATA_DIR}/.ha-world-trash-journal.json" >&2
    return 1
  fi
  for part in "$1" "$1_nether" "$1_the_end"; do
    if [[ -L "${MC_DATA_DIR}/${part}" ]]; then
      log "error" "World start refuses symlink: ${MC_DATA_DIR}/${part}" >&2
      return 1
    fi
  done
}

with_world_operation_lock() {
  if [[ "${HA_WORLD_OPERATION_LOCK_HELD:-}" == 1 ]]; then
    "$@"
    return $?
  fi
  if ! mkdir "${RUNTIME_DATA_DIR}/.ha-world-operation-lock" 2>/dev/null; then
    log "error" "World action active or stale world lock needs inspection; trash journal: ${RUNTIME_DATA_DIR}/.ha-world-trash-journal.json" >&2
    return 1
  fi
  local HA_WORLD_OPERATION_LOCK_HELD=1 result=0 previous_exit_trap world_lock_owner_pid="${BASHPID}"
  previous_exit_trap="$(trap -p EXIT)"
  # fail() exits rather than returning. Release our lock on that path too;
  # a forked backup/server process must never release its parent's lock.
  trap 'if [[ "${BASHPID}" == "${world_lock_owner_pid}" ]]; then rmdir "${RUNTIME_DATA_DIR}/.ha-world-operation-lock"; fi' EXIT
  if world_manager_command recover \
      --options-file "${PERSISTENT_OPTIONS_YAML}" --data-dir "${MC_DATA_DIR}"; then
    "$@" || result=$?
  else
    result=1
  fi
  rmdir "${RUNTIME_DATA_DIR}/.ha-world-operation-lock" || result=1
  trap - EXIT
  if [[ -n "${previous_exit_trap}" ]]; then
    eval "${previous_exit_trap}"
  fi
  return "${result}"
}

world_manager_command() {
  # Scope ownership to this child only; background server/backup processes must
  # never inherit permission to bypass a lock held by their former parent.
  HA_WORLD_OPERATION_LOCK_HELD="${HA_WORLD_OPERATION_LOCK_HELD:-}" \
    RUNTIME_DATA_DIR="${RUNTIME_DATA_DIR}" \
    python3 "${LIB_DIR:-/usr/local/lib/ha-minecraft}/world_manager.py" "$@"
}

copy_dir_contents() {
  local from="$1"
  local to="$2"
  mkdir -p "${to}"
  if [[ -d "${from}" ]]; then
    tar -C "${from}" -cf - . | tar -C "${to}" -xf -
  fi
}

runtime_world_is_current() {
  local generation="${BACKUP_DIR}/.restore-generation"
  [[ ! -e "${MC_DATA_DIR}/.deleted-worlds/$1" ]] || return 1
  [[ ! -f "${generation}" ]] || cmp -s "${generation}" "${RUNTIME_DATA_DIR}/$1/.ha-restore-generation"
}

sync_world_from_media() {
  local level_name="$1"
  validate_world_storage_paths "${level_name}" || return 1
  local world_dir refresh=false deleted_runtime_trash=""
  runtime_world_is_current "${level_name}" || refresh=true
  if [[ -e "${MC_DATA_DIR}/.deleted-worlds/${level_name}" ]]; then
    # Preserve remnants of an interrupted trash operation too; no old world
    # data is discarded when this name is registered again.
    mkdir -p "${MC_DATA_DIR}/trash/worlds" || return 1
    deleted_runtime_trash="$(mktemp -d "${MC_DATA_DIR}/trash/worlds/${level_name}-runtime-XXXXXX")" || return 1
  fi
  for world_dir in "${level_name}" "${level_name}_nether" "${level_name}_the_end"; do
    if [[ "${refresh}" == true ]]; then
      # A restore replaces the whole runtime world, including removed dimensions/files.
      if [[ -n "${deleted_runtime_trash}" ]]; then
        if [[ -e "${RUNTIME_DATA_DIR}/${world_dir}" || -L "${RUNTIME_DATA_DIR}/${world_dir}" ]]; then
          mv "${RUNTIME_DATA_DIR}/${world_dir}" "${deleted_runtime_trash}/${world_dir}" || return 1
        fi
      else
        rm -rf "${RUNTIME_DATA_DIR:?}/${world_dir}" || return 1
      fi
    fi
    if [[ -L "${RUNTIME_DATA_DIR}/${world_dir}" ]]; then
      log "init" "Removing old symlink /data/${world_dir}; Vanilla requires a real directory"
      rm -f "${RUNTIME_DATA_DIR}/${world_dir}" || return 1
    fi
    if [[ -d "${MC_DATA_DIR}/${world_dir}" && ! -e "${RUNTIME_DATA_DIR}/${world_dir}" ]]; then
      log "init" "Copying ${world_dir} from media storage to runtime storage"
      copy_dir_contents "${MC_DATA_DIR}/${world_dir}" "${RUNTIME_DATA_DIR}/${world_dir}" || return 1
    fi
  done
  if [[ "${refresh}" == true ]]; then
    mkdir -p "${RUNTIME_DATA_DIR}/${level_name}" || return 1
    if [[ -f "${BACKUP_DIR}/.restore-generation" ]]; then
      cp "${BACKUP_DIR}/.restore-generation" "${RUNTIME_DATA_DIR}/${level_name}/.ha-restore-generation" || return 1
    fi
    rm -f "${MC_DATA_DIR}/.deleted-worlds/${level_name}" || return 1
  fi
}

sync_world_to_media() {
  local level_name="$1"
  local world_dir
  if ! runtime_world_is_current "${level_name}"; then
    log "sync" "Runtime world predates restore; refusing to overwrite restored media" >&2
    return 1
  fi
  for world_dir in "${level_name}" "${level_name}_nether" "${level_name}_the_end"; do
    if [[ -d "${RUNTIME_DATA_DIR}/${world_dir}" && ! -L "${RUNTIME_DATA_DIR}/${world_dir}" ]]; then
      log "sync" "Copying ${world_dir} to media storage"
      rm -rf "${MC_DATA_DIR}/${world_dir}.sync-tmp" || return 1
      copy_dir_contents "${RUNTIME_DATA_DIR}/${world_dir}" "${MC_DATA_DIR}/${world_dir}.sync-tmp" || return 1
      rm -rf "${MC_DATA_DIR}/${world_dir}" || return 1
      mv "${MC_DATA_DIR}/${world_dir}.sync-tmp" "${MC_DATA_DIR}/${world_dir}" || return 1
    fi
  done
  fix_media_permissions
}

ensure_json_array_file() {
  local path="$1"
  if [[ ! -e "${path}" || ! -s "${path}" ]]; then
    printf '[]\n' > "${path}"
    return 0
  fi
  if ! jq -e 'type == "array"' "${path}" >/dev/null 2>&1; then
    local backup="${path}.invalid-$(date -u +%Y%m%dT%H%M%SZ)"
    log "init" "Moving invalid JSON file ${path} to ${backup}"
    mv "${path}" "${backup}"
    printf '[]\n' > "${path}"
  fi
}

normalize_minecraft_files() {
  for file in ops.json whitelist.json banned-players.json banned-ips.json usercache.json; do
    ensure_json_array_file "${MC_DATA_DIR}/${file}"
  done
}

fix_media_permissions() {
  log "init" "Ensuring media storage permissions"
  chown -R "${MC_UID}:${MC_GID}" "${MC_DATA_DIR}" || true
  chmod -R u+rwX,g+rwX "${MC_DATA_DIR}" || true
}

link_data_storage() {
  local level_name="${1:-world}"
  local server_type="${2:-PAPER}"
  local allow_create="${3:-FALSE}"
  log "init" "Linking Minecraft storage into /data"

  mkdir -p /data
  validate_world_selection "${level_name}" "${allow_create}" || return 1
  if [[ "${server_type}" == "VANILLA" ]]; then
    sync_world_from_media "${level_name}"
  else
    link_data_dir_entry "${level_name}" dir
    if [[ "${server_type}" == "PAPER" || "${server_type}" == "PURPUR" ]]; then
      stage_paper_legacy_dimension "${level_name}_nether"
      stage_paper_legacy_dimension "${level_name}_the_end"
    else
      link_data_dir_entry "${level_name}_nether" dir
      link_data_dir_entry "${level_name}_the_end" dir
    fi
  fi
  for entry in plugins mods logs config libraries versions crash-reports cache; do
    link_data_dir_entry "${entry}" dir
  done
  for entry in eula.txt server.properties ops.json whitelist.json banned-players.json banned-ips.json usercache.json permissions.yml bukkit.yml spigot.yml paper.yml; do
    link_data_dir_entry "${entry}" file
  done
  normalize_minecraft_files
  quarantine_homeassistant_config_leak
  fix_media_permissions
}

has_minecraft_data() {
  local dir="$1"
  [[ -f "${dir}/server.properties" ]] && return 0
  find "${dir}" -mindepth 2 -maxdepth 2 -name level.dat | read -r
}

run_migration() {
  local marker="${MC_DATA_DIR}/.ha_migration_checked"
  [[ -e "${marker}" ]] && has_minecraft_data "${MC_DATA_DIR}" && return 0

  for legacy in "${LEGACY_DIRS[@]}"; do
    if [[ -d "${legacy}" && "${legacy}" != "${MC_DATA_DIR}" ]]; then
      if ! has_minecraft_data "${legacy}"; then
        continue
      fi
      if has_minecraft_data "${MC_DATA_DIR}"; then
        log "init" "Legacy data found at ${legacy}; current data directory already contains Minecraft data, skipping automatic copy"
      else
        log "init" "Copying legacy data from ${legacy} to ${MC_DATA_DIR}"
        tar -C "${legacy}" --exclude='./options.json' -cf - . | tar -C "${MC_DATA_DIR}" -xf -
      fi
      break
    fi
  done

  date -u +%Y-%m-%dT%H:%M:%SZ > "${marker}"
}

rcon_cmd() {
  local command="$1"
  local password="${RCON_PASSWORD:-}"
  local port="${RCON_PORT:-25575}"

  [[ "${ENABLE_RCON:-FALSE}" == "TRUE" ]] || return 0
  [[ -n "${password}" ]] || return 0

  if command -v rcon-cli >/dev/null 2>&1; then
    rcon-cli --host 127.0.0.1 --port "${port}" --password "${password}" "${command}"
  else
    log "rcon" "rcon-cli is unavailable; skipped command"
    return 1
  fi
}


# Only the Vanilla runtime file is managed here. Existing property values win.
prepare_vanilla_hardening() {
  local values
  values="$(python3 - "${LIB_DIR}" "${RUNTIME_DATA_DIR}/server.properties" "${OPTIONS_FILE}" <<'PY'
import json
import sys
sys.path.insert(0, sys.argv[1])
import security
print(json.dumps(security.harden_server_properties(sys.argv[2], security.read_options_json(sys.argv[3]))))
PY
)" || return 1
  export ONLINE_MODE="$(jq -r '."online-mode"' <<< "${values}")"
  export ENABLE_COMMAND_BLOCK="$(jq -r '."enable-command-block"' <<< "${values}")"
  export PREVENT_PROXY_CONNECTIONS="$(jq -r '."prevent-proxy-connections"' <<< "${values}")"
  export NETWORK_COMPRESSION_THRESHOLD="$(jq -r '."network-compression-threshold"' <<< "${values}")"
  export MAX_TICK_TIME="$(jq -r '."max-tick-time"' <<< "${values}")"
  export RATE_LIMIT="$(jq -r '."rate-limit"' <<< "${values}")"
  if jq -e 'has("enforce-secure-profile")' <<< "${values}" >/dev/null; then
    export ENFORCE_SECURE_PROFILE="$(jq -r '."enforce-secure-profile"' <<< "${values}")"
  fi
}
