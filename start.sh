#!/usr/bin/env bash
# Sets up and runs KubeSRE (dashboard + watcher) on Linux, macOS or Git Bash.
#
#   ./start.sh               setup (if needed) and run
#   ./start.sh --reset       also clear demo deployments, dashboard history and audit log, then run
#   ./start.sh --setup-only  install and check everything, do not start the app
#   ./start.sh --stop        stop the dashboard and watcher started by this script
#
# If the file is not executable:  chmod +x start.sh scenario.sh   (or run: bash start.sh)

set -u
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

NAMESPACE="sre-lab"
VENV_DIR=".venv"
PID_FILE=".kubesre.pids"
LOG_DIR="logs"

RESET=0; SETUP_ONLY=0; STOP=0
for arg in "$@"; do
  case "$arg" in
    --reset)      RESET=1 ;;
    --setup-only) SETUP_ONLY=1 ;;
    --stop)       STOP=1 ;;
    -h|--help)    sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg"; exit 1 ;;
  esac
done

step() { printf '\n\033[36m==> %s\033[0m\n' "$1"; }
ok()   { printf '\033[32m    OK  %s\033[0m\n' "$1"; }
warn() { printf '\033[33m    !!  %s\033[0m\n' "$1"; }
fail() { printf '\n\033[31mERROR: %s\033[0m\n' "$1"; exit 1; }

kill_pids() {
  [ -f "$PID_FILE" ] || return 1
  while read -r pid; do
    [[ "$pid" =~ ^[0-9]+$ ]] && kill "$pid" 2>/dev/null
  done < "$PID_FILE"
  rm -f "$PID_FILE"
  return 0
}

# ------------------------------------------------------------------ stop mode
if [ "$STOP" -eq 1 ]; then
  step "Stopping KubeSRE"
  if kill_pids; then ok "Stopped dashboard and watcher"; else warn "No PID file found"; fi
  exit 0
fi

# ------------------------------------------------------------------ python
step "Looking for Python 3.12+"

# venv python lives in bin/ on Linux/macOS and Scripts/ on Git Bash for Windows
venv_python() {
  if   [ -x "$VENV_DIR/bin/python" ];         then echo "$VENV_DIR/bin/python"
  elif [ -x "$VENV_DIR/Scripts/python.exe" ]; then echo "$VENV_DIR/Scripts/python.exe"
  fi
}

py_ok() {  # $1 = interpreter; true if it is Python >= 3.12
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)' 2>/dev/null
}

PY="$(venv_python)"
if [ -z "$PY" ]; then
  BASE_PY=""
  for c in python3.13 python3.12 python3 python; do
    if command -v "$c" >/dev/null 2>&1 && py_ok "$c"; then BASE_PY="$c"; break; fi
  done
  [ -n "$BASE_PY" ] || fail "Python 3.12 or newer not found (sie-sdk requires it). Install it and re-run."
  ok "Using $BASE_PY ($("$BASE_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])'))"

  step "Creating virtual environment ($VENV_DIR)"
  "$BASE_PY" -m venv "$VENV_DIR" || fail "Could not create $VENV_DIR (on Debian/Ubuntu: sudo apt install python3-venv)"
  PY="$(venv_python)"
  [ -n "$PY" ] || fail "venv was created but its python was not found"
  ok "$VENV_DIR created"
else
  py_ok "$PY" || fail "$VENV_DIR uses a Python older than 3.12. Delete the $VENV_DIR folder and re-run."
  ok "$VENV_DIR already exists"
fi

# ------------------------------------------------------------------ dependencies
step "Installing dependencies"
"$PY" -m pip install --quiet --upgrade pip || warn "pip upgrade failed, continuing"
"$PY" -m pip install --quiet -r requirements.txt || fail "pip install -r requirements.txt failed"
ok "Dependencies installed"

"$PY" -c "import sie_sdk, fastmcp, kubernetes, groq, flask, numpy, dotenv" 2>/dev/null \
  || fail "A required package failed to import. Re-run, or check the pip output above."
ok "All packages import correctly"

# ------------------------------------------------------------------ .env
step "Checking .env"
if [ ! -f .env ]; then
  printf 'SIE_API_KEY=\nGROQ_API_KEY=\n' > .env
  fail ".env was missing. I created a template. Fill in SIE_API_KEY and GROQ_API_KEY, then re-run."
fi
for key in SIE_API_KEY GROQ_API_KEY; do
  if ! grep -Eq "^[[:space:]]*${key}[[:space:]]*=[[:space:]]*[^[:space:]]+" .env; then
    fail "$key is empty in .env. Add it and re-run."
  fi
  ok "$key is set"
done

# ------------------------------------------------------------------ kubernetes
step "Checking Kubernetes"
command -v kubectl >/dev/null 2>&1 || fail "kubectl not found. Install it: https://kubernetes.io/docs/tasks/tools/"

if ! kubectl cluster-info >/dev/null 2>&1; then
  if command -v minikube >/dev/null 2>&1; then
    warn "Cluster not reachable. Starting minikube (this can take a few minutes)..."
    minikube start || fail "minikube start failed. Make sure Docker is running."
    kubectl cluster-info >/dev/null 2>&1 || fail "Cluster still not reachable after minikube start."
  else
    fail "Cluster not reachable and minikube is not installed."
  fi
fi
ok "Cluster reachable"

if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  kubectl create namespace "$NAMESPACE" >/dev/null || fail "Could not create namespace $NAMESPACE"
  ok "Namespace $NAMESPACE created"
else
  ok "Namespace $NAMESPACE exists"
fi

# ------------------------------------------------------------------ reset
if [ "$RESET" -eq 1 ]; then
  step "Resetting demo state"
  kubectl delete deployment crashloop-demo oomkilled-demo failedscheduling-demo imagepull-demo \
    -n "$NAMESPACE" --ignore-not-found >/dev/null
  rm -f dashboard_investigations.json dashboard_approvals.json
  if [ -f remediation_audit.jsonl ]; then
    stamp="$(date +%Y%m%d-%H%M%S)"
    mv remediation_audit.jsonl "remediation_audit.$stamp.jsonl"
    ok "Audit log archived as remediation_audit.$stamp.jsonl"
  fi
  ok "Demo deployments and dashboard history cleared"
fi

if [ "$SETUP_ONLY" -eq 1 ]; then
  printf '\n\033[32mSetup complete. Run ./start.sh to start the app.\033[0m\n'
  exit 0
fi

# ------------------------------------------------------------------ run
step "Starting KubeSRE"
kill_pids >/dev/null 2>&1 || true

if (echo > /dev/tcp/127.0.0.1/5001) >/dev/null 2>&1; then
  fail "Port 5001 is already in use. Stop that process, or run ./start.sh --stop."
fi

mkdir -p "$LOG_DIR"
"$PY" dashboard.py > "$LOG_DIR/dashboard.log" 2>&1 &
DASH_PID=$!
ok "Dashboard started (PID $DASH_PID, log: $LOG_DIR/dashboard.log)"

up=0
for _ in $(seq 1 30); do
  sleep 1
  if "$PY" -c "import urllib.request; urllib.request.urlopen('http://localhost:5001/api/stats', timeout=2)" 2>/dev/null; then
    up=1; break
  fi
  kill -0 "$DASH_PID" 2>/dev/null || break
done
if [ "$up" -eq 1 ]; then
  ok "Dashboard is responding"
else
  warn "Dashboard did not answer. Last log lines:"
  tail -n 15 "$LOG_DIR/dashboard.log" 2>/dev/null
  kill "$DASH_PID" 2>/dev/null
  exit 1
fi

cleanup() {
  kill "$DASH_PID" 2>/dev/null
  [ -n "${WATCH_PID:-}" ] && kill "$WATCH_PID" 2>/dev/null
  rm -f "$PID_FILE"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

"$PY" watch_loop.py 2>&1 | tee "$LOG_DIR/watcher.log" &
WATCH_PID=$!
printf '%s\n%s\n' "$DASH_PID" "$WATCH_PID" > "$PID_FILE"
ok "Watcher started (PID $WATCH_PID, log: $LOG_DIR/watcher.log)"

if   command -v xdg-open >/dev/null 2>&1; then xdg-open "http://localhost:5001" >/dev/null 2>&1 &
elif command -v open     >/dev/null 2>&1; then open "http://localhost:5001" >/dev/null 2>&1 &
fi

cat <<EOF

KubeSRE is running.
  Dashboard : http://localhost:5001
  Watcher   : polls $NAMESPACE every 30s (output below)

Break something to see it work (in another terminal):
  ./scenario.sh crashloop
  ./scenario.sh oomkilled
  ./scenario.sh failedscheduling
  ./scenario.sh clean        (run between scenarios)

Stop with Ctrl+C here, or:  ./start.sh --stop
Fresh start:                ./start.sh --reset

EOF

wait "$WATCH_PID"
