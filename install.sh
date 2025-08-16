#!/usr/bin/env sh
# Lantern installer: sets up a systemd oneshot that runs Lantern when Docker is ready.
set -eu

UNIT="lantern.service"

usage() {
  cat <<'EOF'
Lantern installer
Installs a systemd oneshot service that runs `lantern` (compose auto-start)
after Docker is ready. All arguments you pass are forwarded to `lantern`.

Usage:
  sudo ./install.sh [PATTERN ...]     Install/enable the service (forwards patterns)
  ./install.sh --status               Show service status (no root required)
  sudo ./install.sh --uninstall       Disable and remove the service
  ./install.sh --help                 Show this help

Examples:
  sudo ./install.sh /srv/* /opt/projects/*
  ./install.sh --status
  sudo ./install.sh --uninstall

Notes:
  - Creates/updates symlink: /usr/local/bin/lantern -> run.py (on install)
  - Unit name: lantern.service
  - Forwards all args to: /usr/local/bin/lantern (after `--`)
EOF
}

case "${1-}" in
  -h|--help) usage; exit 0 ;;
esac

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
RUN_PY="${SCRIPT_DIR}/run.py"
INSTALL_PY="${SCRIPT_DIR}/lantern/install.py"

case "${1-}" in
  --status|status)
    if ! command -v systemctl >/dev/null 2>&1; then
      echo "systemctl not available on this system." >&2
      exit 3
    fi
    echo "Unit: ${UNIT}"
    systemctl is-enabled "${UNIT}" >/dev/null 2>&1 && echo "enabled: yes" || echo "enabled: no"
    systemctl is-active  "${UNIT}" >/dev/null 2>&1 && echo "active:   yes" || echo "active:   no"
    echo
    exec systemctl status --no-pager "${UNIT}"
    ;;
esac

if [ "${1-}" = "--uninstall" ]; then
  if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root (sudo) for uninstall." >&2
    exit 1
  fi
  python3 "${INSTALL_PY}" uninstall --unit lantern
  echo "Uninstalled ${UNIT}. (Symlink /usr/local/bin/lantern left in place.)"
  exit 0
fi

if [ "$#" -eq 0 ]; then
  usage; exit 2
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root (sudo) for install." >&2
  exit 1
fi

[ -x "${RUN_PY}" ] || chmod +x "${RUN_PY}"
ln -sfn "${RUN_PY}" /usr/local/bin/lantern

python3 "${INSTALL_PY}" install --unit lantern --program /usr/local/bin/lantern --desc "Lantern: ensure Compose stacks are up when Docker is ready" -- --level=4 "$@"

echo "Installed ${UNIT}. Check status with: ./install.sh --status"
