#!/usr/bin/env bash
set -euo pipefail

APP_NAME="pyrouter"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST_DIR="/opt/pyrouter"
SERVICE_NAME="pyrouter.service"
SERVICE_DEST="/etc/systemd/system/${SERVICE_NAME}"
EXAMPLE_PORTS="${SRC_DIR}/ports.ini.example"
SRC_PORTS="${SRC_DIR}/ports.ini"
DEST_PORTS="${DEST_DIR}/ports.ini"
VENV_DIR="${DEST_DIR}/.venv"
PYROUTER_PYTHON_VERSION="${PYROUTER_PYTHON_VERSION:-3.12}"

if [[ ${EUID} -ne 0 ]]; then
  echo "Run as root: sudo ./install-service.sh"
  exit 1
fi

echo "[1/7] Preparing ${DEST_DIR}"
mkdir -p "${DEST_DIR}"

echo "[2/7] Copying application files"
rsync -a --delete \
  --exclude ".git" \
  --exclude "__pycache__" \
  --exclude ".venv" \
  --exclude "ports.ini" \
  "${SRC_DIR}/" "${DEST_DIR}/"

if [[ -f "${SRC_PORTS}" ]]; then
  cp -f "${SRC_PORTS}" "${DEST_PORTS}"
  echo "Overwrote ${DEST_PORTS} from source project ports.ini"
else
  cp -f "${EXAMPLE_PORTS}" "${DEST_PORTS}"
  echo "Source ports.ini missing; overwrote ${DEST_PORTS} from ports.ini.example"
fi

echo "[3/7] Creating/updating virtual environment"
PYTHON_BIN="python3"
if command -v pyenv >/dev/null 2>&1; then
  if pyenv versions --bare | grep -qx "${PYROUTER_PYTHON_VERSION}"; then
    PYTHON_BIN="$(pyenv root)/versions/${PYROUTER_PYTHON_VERSION}/bin/python3"
  else
    echo "pyenv detected; installing Python ${PYROUTER_PYTHON_VERSION}"
    pyenv install -s "${PYROUTER_PYTHON_VERSION}"
    PYTHON_BIN="$(pyenv root)/versions/${PYROUTER_PYTHON_VERSION}/bin/python3"
  fi
fi

"${PYTHON_BIN}" -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${DEST_DIR}/requirements.txt"

echo "[4/7] Installing systemd unit"
install -m 0644 "${DEST_DIR}/${SERVICE_NAME}" "${SERVICE_DEST}"

echo "[5/7] Reloading systemd"
systemctl daemon-reload

echo "[6/7] Enabling service"
systemctl enable "${SERVICE_NAME}"

if systemctl list-unit-files "${SERVICE_NAME}" --no-legend | grep -q "^${SERVICE_NAME}"; then
  if systemctl is-active --quiet "${SERVICE_NAME}"; then
    echo "[7/7] Existing service detected, restarting"
    if ! timeout 25s systemctl restart "${SERVICE_NAME}"; then
      echo "Restart timed out, forcing stop/start"
      systemctl kill -s SIGKILL "${SERVICE_NAME}" || true
      systemctl reset-failed "${SERVICE_NAME}" || true
      systemctl start "${SERVICE_NAME}"
    fi
  else
    echo "[7/7] Service installed but inactive, starting"
    systemctl start "${SERVICE_NAME}"
  fi
else
  echo "[7/7] New service install, starting"
  systemctl start "${SERVICE_NAME}"
fi

systemctl --no-pager --full status "${SERVICE_NAME}" || true

echo
echo "Installation complete."
echo "Useful commands:"
echo "  systemctl status ${SERVICE_NAME}"
echo "  journalctl -u ${SERVICE_NAME} -f"
echo "  systemctl restart ${SERVICE_NAME}"
