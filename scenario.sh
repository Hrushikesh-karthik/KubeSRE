#!/usr/bin/env bash
# Deploys or removes a demo failure in the sre-lab namespace.
#
#   ./scenario.sh crashloop | oomkilled | failedscheduling | imagepull | clean
#
# Run "clean" between scenarios.

set -u
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

NS="sre-lab"

if   [ -x .venv/bin/python ];         then PY=".venv/bin/python"
elif [ -x .venv/Scripts/python.exe ]; then PY=".venv/Scripts/python.exe"
else PY="python3"; fi

case "${1:-}" in
  crashloop)
    # Python client avoids shell JSON-quoting problems
    "$PY" setup_crashloop.py
    ;;
  oomkilled)
    kubectl apply -f scenarios/oomkilled-demo.yaml
    echo "OOMKilled appears after ~20-30s. The watcher will pick it up."
    ;;
  failedscheduling)
    kubectl apply -f scenarios/failedscheduling-demo.yaml
    echo "Pod stays Pending (requests 999Gi memory). The watcher will pick it up."
    ;;
  imagepull)
    kubectl apply -f scenarios/imagepull-demo.yaml
    kubectl rollout status deployment/imagepull-demo -n "$NS" --timeout=60s
    kubectl set image deployment/imagepull-demo nginx=nginx:999999 -n "$NS"
    echo "Image broken. ImagePullBackOff appears in ~15s."
    ;;
  clean)
    kubectl delete deployment crashloop-demo oomkilled-demo failedscheduling-demo imagepull-demo \
      -n "$NS" --ignore-not-found
    echo "Done."
    ;;
  *)
    echo "Usage: $0 crashloop | oomkilled | failedscheduling | imagepull | clean"
    exit 1
    ;;
esac
