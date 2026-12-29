#!/usr/bin/env bash
# Manage the DDR5 RAM Kit Price Radar local web server in the background.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_APP_DIR="${DDR5_RADAR_DIR:-${HOME}/.gemini/antigravity/scratch/uk-ddr5-price-finder}"
if [[ -f "${SCRIPT_DIR}/../server.py" ]]; then
  APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
elif [[ -f "${DEFAULT_APP_DIR}/server.py" ]]; then
  APP_DIR="${DEFAULT_APP_DIR}"
else
  echo "Error: Could not locate server.py" >&2
  exit 1
fi

COMMAND="${1:-status}"
PORT="${2:-8765}"
if ! [[ "${PORT}" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "Error: Invalid port '${PORT}' (expected 1-65535)." >&2
  exit 1
fi

PID_FILE="${APP_DIR}/data/server-${PORT}.pid"
LOG_FILE="${APP_DIR}/server.log"
SHM_DIR="/dev/shm/ddr5-ram-price-radar-$(id -u)"

shm_cache_summary() {
  if [[ -d "${SHM_DIR}" ]]; then
    local count
    count="$(find "${SHM_DIR}" -maxdepth 1 -type f -name '*.json' 2>/dev/null | wc -l | tr -d '[:space:]')"
    if [[ "${count}" -gt 0 ]]; then
      echo "${count} volatile cache file(s) in ${SHM_DIR}"
      return 0
    fi
  fi
  return 1
}

if [[ -x "${APP_DIR}/.venv/bin/python" ]]; then
  PYTHON_BIN="${APP_DIR}/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Error: python3 not found in PATH." >&2
  exit 1
fi

find_port_pids() {
  if command -v ss >/dev/null 2>&1; then
    ss -tlnp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p"$" {print}' | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true
  elif command -v pgrep >/dev/null 2>&1; then
    pgrep -f "server\.py.*--port[= ]${PORT}\b" || true
  fi
}

read_pid_file() {
  if [[ -f "${PID_FILE}" ]]; then
    local pid
    pid="$(tr -d '[:space:]' < "${PID_FILE}")"
    if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
      echo "${pid}"
      return 0
    fi
    rm -f "${PID_FILE}"
  fi
  return 1
}

is_healthy() {
  local out
  out="$(curl --noproxy '*' --max-time 3 -sS "http://127.0.0.1:${PORT}/api/listings?kit=2x16GB&prefer_saved=1&limit=1" 2>/dev/null || true)"
  [[ "${out}" == *'"scanned_at"'* ]]
}

cmd_status() {
  local pid="" ext_pids=""
  if pid="$(read_pid_file)"; then
    if is_healthy; then
      echo "Running (PID ${pid}) at http://127.0.0.1:${PORT} [HTTP OK]"
    else
      echo "Running (PID ${pid}) at http://127.0.0.1:${PORT} [HTTP not responding yet]"
    fi
    local shm_info=""
    if shm_info="$(shm_cache_summary)"; then
      echo "RAM cache: ${shm_info}"
    fi
    return 0
  fi

  ext_pids="$(find_port_pids | tr '\n' ' ' | xargs || true)"
  if [[ -n "${ext_pids}" ]] || is_healthy; then
    echo "Running externally on port ${PORT}${ext_pids:+ (PID ${ext_pids})} at http://127.0.0.1:${PORT}"
    return 0
  fi

  echo "Stopped (port ${PORT})"
  return 1
}

cmd_start() {
  local pid="" ext_pids=""
  if pid="$(read_pid_file)"; then
    echo "Already running (PID ${pid}) at http://127.0.0.1:${PORT}"
    return 0
  fi

  ext_pids="$(find_port_pids | tr '\n' ' ' | xargs || true)"
  if [[ -n "${ext_pids}" ]] || is_healthy; then
    echo "Port ${PORT} is already serving${ext_pids:+ (PID ${ext_pids})} at http://127.0.0.1:${PORT}"
    return 0
  fi

  mkdir -p "${APP_DIR}/data"
  (
    cd "${APP_DIR}"
    nohup "${PYTHON_BIN}" -u server.py --port "${PORT}" > "${LOG_FILE}" 2>&1 < /dev/null &
    echo $! > "${PID_FILE}"
  )
  pid="$(cat "${PID_FILE}")"

  for _ in $(seq 1 20); do
    if ! kill -0 "${pid}" 2>/dev/null; then
      echo "Server failed to start; recent log output:" >&2
      tail -n 20 "${LOG_FILE}" >&2 || true
      rm -f "${PID_FILE}"
      exit 1
    fi
    if is_healthy; then
      echo "Started (PID ${pid}) at http://127.0.0.1:${PORT}"
      return 0
    fi
    sleep 0.25
  done

  echo "Started (PID ${pid}) at http://127.0.0.1:${PORT} (check ${LOG_FILE} if still warming up)"
}

cmd_stop() {
  local pid=""
  if pid="$(read_pid_file)"; then
    kill "${pid}" 2>/dev/null || true
    # Allow up to 30s for in-flight live scans or POST saves to finish before SIGKILL
    for _ in $(seq 1 120); do
      if ! kill -0 "${pid}" 2>/dev/null; then
        rm -f "${PID_FILE}"
        echo "Stopped (PID ${pid})"
        return 0
      fi
      sleep 0.25
    done
    kill -9 "${pid}" 2>/dev/null || true
    rm -f "${PID_FILE}"
    echo "Stopped forcefully (PID ${pid})"
    return 0
  fi

  local ext_pids=""
  ext_pids="$(find_port_pids | tr '\n' ' ' | xargs || true)"
  if [[ -n "${ext_pids}" ]]; then
    echo "Port ${PORT} is managed externally (PID ${ext_pids}); stop it via the host terminal or task manager." >&2
    return 1
  fi

  echo "Not running (port ${PORT})"
}

cmd_logs() {
  if [[ ! -f "${LOG_FILE}" ]]; then
    echo "No log file at ${LOG_FILE}"
    return 0
  fi
  tail -n 50 "${LOG_FILE}"
}

case "${COMMAND}" in
  start)
    cmd_start
    ;;
  stop)
    cmd_stop
    ;;
  restart)
    local shm_info=""
    if shm_info="$(shm_cache_summary)"; then
      echo "Preserving ${shm_info} across restart"
    fi
    cmd_stop || true
    cmd_start
    ;;
  status)
    cmd_status
    ;;
  logs)
    cmd_logs
    ;;
  *)
    echo "Usage: $0 {start|stop|restart|status|logs} [port]" >&2
    exit 2
    ;;
esac
