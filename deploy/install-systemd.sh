#!/usr/bin/env bash
# Installs KubeSRE as systemd services so it keeps running after you close the
# terminal, restarts if it crashes, and starts again after a reboot.
#
#   sudo ./deploy/install-systemd.sh                  dashboard + watcher
#   sudo ./deploy/install-systemd.sh --with-minikube  also start minikube at boot
#   sudo ./deploy/install-systemd.sh --uninstall      remove the services
#
# Run ./start.sh --setup-only first (creates .venv, checks .env and the cluster).

set -eu

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo."; exit 1; }

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-}"
[ -n "$RUN_USER" ] && [ "$RUN_USER" != "root" ] || { echo "Run as a normal user with sudo (not as root directly). The services must run as the user who owns the kubeconfig."; exit 1; }

UNIT_DIR="/etc/systemd/system"
WITH_MINIKUBE=0

for arg in "$@"; do
  case "$arg" in
    --with-minikube) WITH_MINIKUBE=1 ;;
    --uninstall)
      systemctl disable --now kubesre-watcher kubesre-dashboard kubesre-minikube 2>/dev/null || true
      rm -f "$UNIT_DIR"/kubesre-*.service
      systemctl daemon-reload
      echo "KubeSRE services removed."
      exit 0 ;;
    *) echo "Unknown option: $arg"; exit 1 ;;
  esac
done

[ -x "$PROJECT_DIR/.venv/bin/python" ] || { echo "Missing $PROJECT_DIR/.venv. Run ./start.sh --setup-only first."; exit 1; }
[ -f "$PROJECT_DIR/.env" ]            || { echo "Missing $PROJECT_DIR/.env with SIE_API_KEY and GROQ_API_KEY."; exit 1; }

echo "Project : $PROJECT_DIR"
echo "User    : $RUN_USER"

AFTER_CLUSTER=""
if [ "$WITH_MINIKUBE" -eq 1 ]; then
  MINIKUBE_BIN="$(command -v minikube || true)"
  [ -n "$MINIKUBE_BIN" ] || { echo "minikube not found in PATH."; exit 1; }
  id -nG "$RUN_USER" | tr ' ' '\n' | grep -qx docker \
    || { echo "User $RUN_USER is not in the docker group. Run: sudo usermod -aG docker $RUN_USER  (then log out and in)."; exit 1; }

  cat > "$UNIT_DIR/kubesre-minikube.service" <<EOF
[Unit]
Description=Minikube cluster for KubeSRE
After=docker.service network-online.target
Requires=docker.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=$RUN_USER
Environment=HOME=$(getent passwd "$RUN_USER" | cut -d: -f6)
ExecStart=$MINIKUBE_BIN start
ExecStop=$MINIKUBE_BIN stop
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
EOF
  AFTER_CLUSTER="kubesre-minikube.service"
fi

cat > "$UNIT_DIR/kubesre-dashboard.service" <<EOF
[Unit]
Description=KubeSRE dashboard
After=network-online.target $AFTER_CLUSTER
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=PYTHONUNBUFFERED=1
# Listen on localhost only. Reach it with an SSH tunnel (see notes).
Environment=KUBESRE_HOST=127.0.0.1
ExecStart=$PROJECT_DIR/.venv/bin/python dashboard.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > "$UNIT_DIR/kubesre-watcher.service" <<EOF
[Unit]
Description=KubeSRE incident watcher
After=network-online.target kubesre-dashboard.service $AFTER_CLUSTER
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$PROJECT_DIR/.venv/bin/python watch_loop.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
[ "$WITH_MINIKUBE" -eq 1 ] && systemctl enable --now kubesre-minikube.service
systemctl enable --now kubesre-dashboard.service kubesre-watcher.service

echo
echo "Installed and started. Check with:"
echo "  systemctl status kubesre-dashboard kubesre-watcher"
echo "  journalctl -u kubesre-watcher -f        (live watcher log)"
echo "  journalctl -u kubesre-dashboard -f"
