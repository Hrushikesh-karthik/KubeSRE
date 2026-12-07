"""
Shared file-based state between watch_loop.py and dashboard.py.

Both processes read and write the same JSON files on disk.
Watch loop writes investigations and reads approvals.
Dashboard reads investigations and writes approvals.
"""

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

STATE_FILE    = Path("dashboard_investigations.json")
APPROVAL_FILE = Path("dashboard_approvals.json")
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _read_investigations():
    if not STATE_FILE.exists():
        return []
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _write_investigations(data):
    STATE_FILE.write_text(json.dumps(data, default=str), encoding="utf-8")


def _read_approvals():
    if not APPROVAL_FILE.exists():
        return {}
    try:
        return json.loads(APPROVAL_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_approvals(data):
    APPROVAL_FILE.write_text(json.dumps(data, default=str), encoding="utf-8")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def new_investigation(pod_name, deployment):
    """Create a new investigation entry and persist it. Returns the dict."""
    inv = {
        "id": str(uuid.uuid4())[:8],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "pod": pod_name,
        "deployment": deployment or "",
        "incident": None,
        "similarity": None,
        "accepted": False,
        "rankings": [],
        "runbook_hits": [],
        "llm_reasoning": None,
        "evidence": None,
        "status": "investigating",
        "proposal": None,
        "approval_phrase": None,
        "result": None,
        "verification": None,
    }
    with _lock:
        data = _read_investigations()
        data.insert(0, inv)
        if len(data) > 50:
            data = data[:50]
        _write_investigations(data)
    return inv


def update(inv, **kwargs):
    """Update fields on inv and persist the whole list."""
    with _lock:
        inv.update(kwargs)
        data = _read_investigations()
        # Replace the matching entry by id
        for i, entry in enumerate(data):
            if entry.get("id") == inv.get("id"):
                data[i] = inv
                break
        else:
            # Not found — insert at front
            data.insert(0, inv)
        _write_investigations(data)


def get_all():
    """Return all investigations, newest first."""
    with _lock:
        return _read_investigations()


def set_approval(phrase, decision):
    """Dashboard calls this when the user clicks Approve or Reject."""
    with _lock:
        data = _read_approvals()
        data[phrase] = decision
        _write_approvals(data)


def consume_approval(phrase):
    """
    Watch loop calls this to check for a pending approval decision.
    Returns 'approved', 'rejected', or None. Removes the entry once read.
    """
    with _lock:
        data = _read_approvals()
        decision = data.pop(phrase, None)
        if decision is not None:
            _write_approvals(data)
        return decision
