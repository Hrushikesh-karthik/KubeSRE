"""
KubeSRE Dashboard  —  http://localhost:5001

Pages:
  /           Main dashboard — live cluster + active incident flow
  /history    All past investigations with full details
  /stats      Metrics and evaluation numbers

Run:
    python dashboard.py
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request
from kubernetes import client, config

import dashboard_state as ds

config.load_kube_config()
v1     = client.CoreV1Api()
apps_v1 = client.AppsV1Api()

AUDIT_FILE = Path("remediation_audit.jsonl")
NAMESPACE  = "sre-lab"
app = Flask(__name__)


# ── Kubernetes helpers ────────────────────────────────────────────────────

def k8s_pods():
    pods_raw = v1.list_namespaced_pod(NAMESPACE)

    # Find the current RS name for each deployment (highest revision)
    current_rs = {}
    try:
        for rs in apps_v1.list_namespaced_replica_set(NAMESPACE).items:
            owners = rs.metadata.owner_references or []
            for owner in owners:
                if owner.kind != "Deployment":
                    continue
                revision = int((rs.metadata.annotations or {}).get(
                    "deployment.kubernetes.io/revision", "0"))
                prev = current_rs.get(owner.name)
                if prev is None or revision > prev[0]:
                    current_rs[owner.name] = (revision, rs.metadata.name)
    except Exception:
        pass

    # Build set of current RS names
    current_rs_names = {v[1] for v in current_rs.values()}

    results = []
    for pod in pods_raw.items:
        # Skip pods with a deletion timestamp (already terminating)
        if pod.metadata.deletion_timestamp:
            continue

        # Determine if this pod belongs to a current or old RS
        pod_rs = None
        for owner in (pod.metadata.owner_references or []):
            if owner.kind == "ReplicaSet":
                pod_rs = owner.name
                break

        is_old_rs = (pod_rs is not None
                     and current_rs_names
                     and pod_rs not in current_rs_names)

        containers = []
        for cs in (pod.status.container_statuses or []):
            st = cs.state
            if st.waiting:      s, msg = st.waiting.reason,    st.waiting.message
            elif st.terminated: s, msg = st.terminated.reason, st.terminated.message
            elif st.running:    s, msg = "Running",            None
            else:               s, msg = "Unknown",            None
            lr = (cs.last_state.terminated.reason
                  if cs.last_state and cs.last_state.terminated else None)
            containers.append({
                "name": cs.name, "state": s, "message": msg,
                "restarts": cs.restart_count,
                "last_terminated_reason": lr,
                "ready": cs.ready,
            })

        healthy = (
            not is_old_rs
            and pod.status.phase == "Running"
            and all(c["state"] == "Running" for c in containers)
            and all(c["ready"] for c in containers)
        )

        results.append({
            "name": pod.metadata.name,
            "phase": pod.status.phase or "Unknown",
            "node": pod.spec.node_name,
            "containers": containers,
            "healthy": healthy,
            "age": _age(pod.metadata.creation_timestamp),
            "is_old_rs": is_old_rs,
        })

    return results


def k8s_nodes():
    results = []
    for node in v1.list_node().items:
        alloc = node.status.allocatable or {}
        conds = {c.type: c.status for c in (node.status.conditions or [])}
        mem_ki = int(alloc.get("memory", "0Ki").replace("Ki", ""))
        results.append({"name": node.metadata.name, "ready": conds.get("Ready", "Unknown"),
                        "cpu": alloc.get("cpu", "?"), "memory_mi": mem_ki // 1024})
    return results


def k8s_deployments():
    results = []
    for d in apps_v1.list_namespaced_deployment(NAMESPACE).items:
        s = d.status
        results.append({"name": d.metadata.name, "desired": d.spec.replicas or 0,
                        "ready": s.ready_replicas or 0, "available": s.available_replicas or 0,
                        "image": d.spec.template.spec.containers[0].image
                                 if d.spec.template.spec.containers else "?"})
    return results


def _age(ts):
    if not ts: return "?"
    s = int((datetime.now(timezone.utc) - ts).total_seconds())
    if s < 60: return f"{s}s"
    if s < 3600: return f"{s//60}m"
    return f"{s//3600}h{(s%3600)//60}m"


def audit_records(limit=100):
    if not AUDIT_FILE.exists(): return []
    lines = AUDIT_FILE.read_text().strip().splitlines()
    out = []
    for line in lines[-limit:]:
        try: out.append(json.loads(line))
        except: pass
    return list(reversed(out))


def stats():
    records = audit_records(10000)
    s = dict(proposed=0, approved=0, rejected=0, blocked=0, executed=0, verified=0, failed=0)
    for r in records:
        a = r.get("action", "")
        if a == "REMEDIATION_PROPOSED":           s["proposed"]  += 1
        elif a == "REMEDIATION_APPROVED":         s["approved"]  += 1
        elif a == "REMEDIATION_REJECTED":         s["rejected"]  += 1
        elif a == "REMEDIATION_BLOCKED":          s["blocked"]   += 1
        elif a == "REMEDIATION_EXECUTED":         s["executed"]  += 1
        elif a == "REMEDIATION_VERIFIED":         s["verified"]  += 1
        elif a == "REMEDIATION_VERIFICATION_FAILED": s["failed"] += 1
    s["total"] = len(records)
    return s


# ── API ───────────────────────────────────────────────────────────────────

@app.route("/api/pods")        
def api_pods():        return jsonify(k8s_pods())

@app.route("/api/nodes")       
def api_nodes():       return jsonify(k8s_nodes())

@app.route("/api/deployments") 
def api_deps():        return jsonify(k8s_deployments())

@app.route("/api/audit")       
def api_audit():       return jsonify(audit_records())

@app.route("/api/stats")       
def api_stats():       return jsonify(stats())

@app.route("/api/investigations")
def api_investigations(): return jsonify(ds.get_all())


@app.route("/api/approve", methods=["POST"])
def api_approve():
    data   = request.get_json()
    phrase = data.get("phrase", "")
    action = data.get("action", "")   # "approved" or "rejected"
    if phrase and action in ("approved", "rejected"):
        ds.set_approval(phrase, action)
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Missing phrase or action"}), 400


# ── HTML pages ────────────────────────────────────────────────────────────

COMMON_CSS = """
<style>
:root{
  --bg:#0a0e1a;--surface:#111827;--surface2:#1a2235;--surface3:#1e2d45;
  --border:#1e3a5f;--text:#e2e8f0;--muted:#64748b;
  --green:#22c55e;--red:#ef4444;--yellow:#f59e0b;
  --blue:#3b82f6;--purple:#a855f7;--cyan:#06b6d4;--orange:#f97316;
  --green-dim:rgba(34,197,94,.12);--red-dim:rgba(239,68,68,.12);
  --yellow-dim:rgba(245,158,11,.12);--blue-dim:rgba(59,130,246,.12);
  --purple-dim:rgba(168,85,247,.12);--orange-dim:rgba(249,115,22,.12);
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif;font-size:14px;min-height:100vh}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}

/* Nav */
nav{background:var(--surface);border-bottom:1px solid var(--border);padding:0 24px;display:flex;align-items:center;gap:0;position:sticky;top:0;z-index:200}
.nav-brand{display:flex;align-items:center;gap:10px;padding:14px 0;margin-right:32px}
.nav-logo{width:30px;height:30px;background:linear-gradient(135deg,var(--blue),var(--purple));border-radius:7px;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:14px}
.nav-title{font-size:15px;font-weight:700;letter-spacing:-.3px}
.nav-sub{font-size:11px;color:var(--muted)}
.nav-link{padding:16px 14px;font-size:13px;color:var(--muted);border-bottom:2px solid transparent;transition:all .15s}
.nav-link:hover{color:var(--text);text-decoration:none}
.nav-link.active{color:var(--blue);border-bottom-color:var(--blue)}
.nav-right{margin-left:auto;display:flex;align-items:center;gap:16px}
.live-pill{display:flex;align-items:center;gap:6px;background:var(--green-dim);border:1px solid rgba(34,197,94,.3);border-radius:20px;padding:4px 12px;font-size:12px;color:var(--green);font-weight:600}
.live-dot{width:7px;height:7px;background:var(--green);border-radius:50%;animation:pulse 2s infinite}
@keyframes pulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.4;transform:scale(.7)}}
.ns-badge{background:var(--surface2);border:1px solid var(--border);border-radius:20px;padding:4px 12px;font-size:11px;color:var(--cyan);font-family:monospace}
.update-time{font-size:11px;color:var(--muted)}

/* Page */
.page{padding:24px;max-width:1400px;margin:0 auto}
.page-title{font-size:20px;font-weight:700;margin-bottom:4px}
.page-sub{color:var(--muted);font-size:13px;margin-bottom:24px}

/* Cards */
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;overflow:hidden;margin-bottom:20px}
.card-header{padding:14px 20px;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between}
.card-title{font-size:13px;font-weight:600;display:flex;align-items:center;gap:8px}
.card-body{padding:0}

/* Grid */
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-bottom:20px}
.grid3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:16px;margin-bottom:20px}
.grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:20px}
@media(max-width:1100px){.grid4{grid-template-columns:repeat(2,1fr)}.grid3{grid-template-columns:1fr 1fr}}
@media(max-width:768px){.grid2,.grid3,.grid4{grid-template-columns:1fr}}

/* Stat tiles */
.stat{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:18px 20px}
.stat-label{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px;font-weight:500}
.stat-value{font-size:32px;font-weight:800;margin:6px 0 2px}
.stat-hint{font-size:11px;color:var(--muted)}

/* Badges */
.badge{display:inline-flex;align-items:center;gap:5px;padding:3px 10px;border-radius:20px;font-size:11px;font-weight:600;white-space:nowrap}
.b-green{background:var(--green-dim);color:var(--green)}
.b-red{background:var(--red-dim);color:var(--red)}
.b-yellow{background:var(--yellow-dim);color:var(--yellow)}
.b-blue{background:var(--blue-dim);color:var(--blue)}
.b-purple{background:var(--purple-dim);color:var(--purple)}
.b-orange{background:var(--orange-dim);color:var(--orange)}
.b-muted{background:rgba(100,116,139,.12);color:var(--muted)}

/* Table rows */
.trow{display:grid;padding:11px 20px;border-bottom:1px solid var(--border);align-items:center;transition:background .1s}
.trow:last-child{border-bottom:none}
.trow:hover{background:var(--surface2)}
.thead{display:grid;padding:8px 20px;border-bottom:1px solid var(--border);font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;font-weight:600}
.mono{font-family:monospace;font-size:12px}
.truncate{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

/* Scroll */
.scroll{overflow-y:auto}
.h300{max-height:300px}
.h400{max-height:400px}
.h500{max-height:500px}

/* Colors */
.c-green{color:var(--green)}.c-red{color:var(--red)}.c-yellow{color:var(--yellow)}
.c-blue{color:var(--blue)}.c-purple{color:var(--purple)}.c-muted{color:var(--muted)}
.c-orange{color:var(--orange)}

/* Empty */
.empty{padding:40px;text-align:center;color:var(--muted)}
.empty-icon{font-size:36px;margin-bottom:10px}
.empty-text{font-size:13px}
</style>
"""

# ── Main dashboard ────────────────────────────────────────────────────────

MAIN_HTML = COMMON_CSS + """
<nav>
  <div class="nav-brand">
    <div class="nav-logo">K</div>
    <div><div class="nav-title">KubeSRE</div><div class="nav-sub">AI Incident Agent</div></div>
  </div>
  <a href="/" class="nav-link active">🏠 Dashboard</a>
  <a href="/history" class="nav-link">📋 History</a>
  <a href="/stats" class="nav-link">📊 Stats</a>
  <div class="nav-right">
    <span class="ns-badge">sre-lab</span>
    <div class="live-pill"><div class="live-dot"></div>LIVE</div>
    <span class="update-time" id="upd">—</span>
  </div>
</nav>

<div class="page">
  <div class="page-title">Live Cluster + AI Agent</div>
  <div class="page-sub">The agent watches your cluster continuously. When something breaks it investigates, reasons with AI, and asks for your approval before fixing it.</div>

  <!-- Active incident card — shown when agent is working -->
  <div id="incidentCard" style="display:none;margin-bottom:20px">
    <div class="card" style="border-color:#f59e0b;border-width:2px">
      <div class="card-header" style="background:rgba(245,158,11,.08)">
        <div class="card-title" style="color:var(--yellow)">
          ⚠️ Active Incident — Agent is working
        </div>
        <span id="incStatus" class="badge b-yellow">Investigating</span>
      </div>
      <div class="card-body" style="padding:20px">

        <!-- Step indicators -->
        <div style="display:flex;gap:0;margin-bottom:24px;position:relative">
          <div style="position:absolute;top:16px;left:0;right:0;height:2px;background:var(--border);z-index:0"></div>
          <div id="stepBar" style="position:absolute;top:16px;left:0;height:2px;background:var(--blue);z-index:1;transition:width .4s;width:0%"></div>
          <div id="step1" class="step-node" onclick="showTab('evidence')">
            <div class="step-circle">1</div><div class="step-label">Evidence</div>
          </div>
          <div id="step2" class="step-node" onclick="showTab('diagnosis')">
            <div class="step-circle">2</div><div class="step-label">SIE Classification</div>
          </div>
          <div id="step3" class="step-node" onclick="showTab('runbook')">
            <div class="step-circle">3</div><div class="step-label">Runbook</div>
          </div>
          <div id="step4" class="step-node" onclick="showTab('reasoning')">
            <div class="step-circle">4</div><div class="step-label">AI Reasoning</div>
          </div>
          <div id="step5" class="step-node" onclick="showTab('approval')">
            <div class="step-circle">5</div><div class="step-label">Approval</div>
          </div>
          <div id="step6" class="step-node" onclick="showTab('result')">
            <div class="step-circle">6</div><div class="step-label">Result</div>
          </div>
        </div>

        <!-- Tab content -->
        <div id="tab-evidence"  class="tab-pane" style="display:none"></div>
        <div id="tab-diagnosis" class="tab-pane" style="display:none"></div>
        <div id="tab-runbook"   class="tab-pane" style="display:none"></div>
        <div id="tab-reasoning" class="tab-pane" style="display:none"></div>
        <div id="tab-approval"  class="tab-pane" style="display:none"></div>
        <div id="tab-result"    class="tab-pane" style="display:none"></div>

      </div>
    </div>
  </div>

  <!-- Cluster health row -->
  <div class="grid2">
    <!-- Pods -->
    <div class="card">
      <div class="card-header">
        <div class="card-title">🫛 Pods <span id="podBadge" class="badge b-muted" style="margin-left:6px">—</span></div>
        <span style="font-size:11px;color:var(--muted)">sre-lab namespace</span>
      </div>
      <div class="card-body">
        <div class="thead" style="grid-template-columns:2fr 1fr 1fr 60px">
          <span>Pod name</span><span>Phase</span><span>State</span><span>Restarts</span>
        </div>
        <div class="scroll h300" id="podList">
          <div class="empty"><div class="empty-icon">🔄</div><div class="empty-text">Loading...</div></div>
        </div>
      </div>
    </div>

    <!-- Deployments + Node -->
    <div>
      <div class="card" style="margin-bottom:16px">
        <div class="card-header">
          <div class="card-title">🚀 Deployments</div>
        </div>
        <div class="card-body">
          <div class="thead" style="grid-template-columns:2fr 80px 2fr">
            <span>Name</span><span>Ready</span><span>Image</span>
          </div>
          <div id="depList">
            <div class="empty"><div class="empty-icon">🔄</div></div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-header">
          <div class="card-title">🖥️ Node</div>
        </div>
        <div class="card-body" id="nodeBox">
          <div class="empty"><div class="empty-icon">🔄</div></div>
        </div>
      </div>
    </div>
  </div>

</div>

<style>
.step-node{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;cursor:pointer;position:relative;z-index:2}
.step-circle{width:32px;height:32px;border-radius:50%;background:var(--surface2);border:2px solid var(--border);display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;color:var(--muted);transition:all .2s}
.step-label{font-size:11px;color:var(--muted);text-align:center;white-space:nowrap;font-weight:500}
.step-node.done .step-circle{background:var(--green-dim);border-color:var(--green);color:var(--green)}
.step-node.active .step-circle{background:var(--blue-dim);border-color:var(--blue);color:var(--blue)}
.step-node.active .step-label{color:var(--blue)}
.step-node.waiting .step-circle{background:var(--yellow-dim);border-color:var(--yellow);color:var(--yellow)}
.tab-pane{background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:16px}
.info-row{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border);font-size:13px}
.info-row:last-child{border-bottom:none}
.info-label{color:var(--muted);min-width:160px}
.info-value{font-weight:500;text-align:right;font-family:monospace;font-size:12px}
.ranking-row{display:flex;justify-content:space-between;align-items:center;padding:5px 0;font-size:12px}
.rank-bar-bg{flex:1;height:6px;background:var(--border);border-radius:3px;margin:0 12px}
.rank-bar{height:6px;border-radius:3px;background:var(--blue);transition:width .3s}
pre.evidence-box{font-family:monospace;font-size:11px;line-height:1.6;white-space:pre-wrap;color:var(--muted);max-height:220px;overflow-y:auto}
.runbook-hit{margin-bottom:12px;padding:10px 14px;background:var(--surface);border:1px solid var(--border);border-radius:7px}
.runbook-hit-title{font-size:12px;font-weight:600;color:var(--cyan);margin-bottom:4px}
.runbook-hit-snippet{font-size:11px;color:var(--muted);line-height:1.6}
.reasoning-box{font-size:13px;line-height:1.8;white-space:pre-wrap;color:var(--text)}
.approval-box{text-align:center;padding:16px 0}
.approval-title{font-size:16px;font-weight:700;margin-bottom:6px}
.approval-sub{color:var(--muted);font-size:13px;margin-bottom:20px}
.approval-proposal{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:14px 18px;margin-bottom:20px;text-align:left}
.approval-proposal-row{display:flex;justify-content:space-between;padding:4px 0;font-size:12px}
.approval-proposal-row span:first-child{color:var(--muted)}
.approval-proposal-row span:last-child{font-family:monospace;color:var(--text)}
.btn-approve{background:var(--green);color:#000;border:none;border-radius:8px;padding:12px 32px;font-size:15px;font-weight:700;cursor:pointer;transition:all .15s;margin-right:12px}
.btn-approve:hover{background:#16a34a;transform:translateY(-1px)}
.btn-reject{background:var(--red-dim);color:var(--red);border:1px solid var(--red);border-radius:8px;padding:12px 32px;font-size:15px;font-weight:700;cursor:pointer;transition:all .15s}
.btn-reject:hover{background:rgba(239,68,68,.2);transform:translateY(-1px)}
.result-box{text-align:center;padding:16px}
.result-icon{font-size:48px;margin-bottom:12px}
.result-title{font-size:18px;font-weight:700;margin-bottom:6px}
.result-sub{color:var(--muted);font-size:13px}
.blocked-box{background:var(--yellow-dim);border:1px solid rgba(245,158,11,.3);border-radius:8px;padding:16px;text-align:left}
.blocked-title{font-size:14px;font-weight:700;color:var(--yellow);margin-bottom:6px}
.blocked-body{font-size:13px;color:var(--text);line-height:1.7}
</style>

<script>
let currentInv = null;
let activeTab = 'evidence';

function showTab(tab) {
  document.querySelectorAll('.tab-pane').forEach(p => p.style.display = 'none');
  const el = document.getElementById('tab-' + tab);
  if (el) el.style.display = 'block';
  activeTab = tab;
}

function stateBadge(state) {
  const map = {
    Running:            ['b-green',  '● Running'],
    OOMKilled:          ['b-red',    '● OOMKilled'],
    CrashLoopBackOff:   ['b-red',    '● CrashLoop'],
    Error:              ['b-red',    '● Error'],
    ImagePullBackOff:   ['b-yellow', '● ImagePull'],
    ErrImagePull:       ['b-yellow', '● ErrImagePull'],
    Pending:            ['b-yellow', '● Pending'],
    ContainerCreating:  ['b-yellow', '● Creating'],
    Unknown:            ['b-muted',  '● Unknown'],
  };
  const e = map[state] || ['b-muted', '● ' + (state||'?')];
  return `<span class="badge ${e[0]}">${e[1]}</span>`;
}

function incidentColor(inc) {
  const map = {CrashLoopBackOff:'b-red',OOMKilled:'b-red',
    ImagePullBackOff:'b-yellow',FailedScheduling:'b-yellow',Pending:'b-yellow',Unknown:'b-muted'};
  return map[inc] || 'b-blue';
}

async function refresh() {
  const now = new Date().toLocaleTimeString('en-US',{hour12:false});
  document.getElementById('upd').textContent = 'Updated ' + now;

  const [pods, nodes, deps, invs] = await Promise.all([
    fetch('/api/pods').then(r=>r.json()).catch(()=>[]),
    fetch('/api/nodes').then(r=>r.json()).catch(()=>[]),
    fetch('/api/deployments').then(r=>r.json()).catch(()=>[]),
    fetch('/api/investigations').then(r=>r.json()).catch(()=>[]),
  ]);

  renderPods(pods);
  renderNodes(nodes);
  renderDeployments(deps);

  // Find the most recent non-healthy investigation
  const active = invs.find(i => !['verified','failed'].includes(i.status)) || invs[0];
  if (active) renderIncident(active);
  else document.getElementById('incidentCard').style.display = 'none';
}

function renderPods(pods) {
  const el = document.getElementById('podList');
  document.getElementById('podBadge').textContent = pods.length;
  if (!pods.length) {
    el.innerHTML = '<div class="empty"><div class="empty-icon">✅</div><div class="empty-text">No pods in sre-lab</div></div>';
    return;
  }
  el.innerHTML = pods.map(p => {
    const cs = p.containers[0] || {};

    // Old RS pods (from a previous deployment revision being scaled down)
    // show a neutral "Scaling down" state instead of a fake error
    if (p.is_old_rs) {
      return `<div class="trow" style="grid-template-columns:2fr 1fr 1fr 60px;opacity:0.45">
        <div class="mono truncate" title="${p.name}" style="font-size:11px">${p.name}</div>
        <div><span class="badge b-muted">● ${p.phase}</span></div>
        <div><span class="badge b-muted" title="Old ReplicaSet being scaled down after rollout">↓ Scaling down</span></div>
        <div style="font-family:monospace;font-size:13px;text-align:center;color:var(--muted)">${cs.restarts ?? '—'}</div>
      </div>`;
    }

    const displayState = (cs.last_terminated_reason === 'OOMKilled' && cs.state !== 'Running')
      ? 'OOMKilled' : (cs.state || p.phase);
    return `<div class="trow" style="grid-template-columns:2fr 1fr 1fr 60px">
      <div class="mono truncate" title="${p.name}">${p.name}</div>
      <div>${stateBadge(p.phase)}</div>
      <div>${stateBadge(displayState)}</div>
      <div style="font-family:monospace;font-size:13px;text-align:center">${cs.restarts ?? '—'}</div>
    </div>`;
  }).join('');
}

function renderNodes(nodes) {
  const el = document.getElementById('nodeBox');
  if (!nodes.length) { el.innerHTML = '<div class="empty">No nodes</div>'; return; }
  el.innerHTML = nodes.map(n => `
    <div style="padding:14px 20px">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
        <span class="mono" style="font-size:13px;font-weight:600">${n.name}</span>
        <span class="badge ${n.ready==='True'?'b-green':'b-red'}">${n.ready==='True'?'● Ready':'● NotReady'}</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
        <div style="background:var(--surface2);border-radius:7px;padding:10px 12px">
          <div style="font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px">CPU (allocatable)</div>
          <div style="font-size:20px;font-weight:700;color:var(--blue);margin-top:2px">${n.cpu}</div>
        </div>
        <div style="background:var(--surface2);border-radius:7px;padding:10px 12px">
          <div style="font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px">Memory (allocatable)</div>
          <div style="font-size:20px;font-weight:700;color:var(--purple);margin-top:2px">${n.memory_mi.toLocaleString()} Mi</div>
        </div>
      </div>
    </div>`).join('');
}

function renderDeployments(deps) {
  const el = document.getElementById('depList');
  if (!deps.length) { el.innerHTML = '<div class="empty">No deployments</div>'; return; }
  el.innerHTML = deps.map(d => {
    const ok = d.ready >= d.desired && d.desired > 0;
    return `<div class="trow" style="grid-template-columns:2fr 80px 2fr">
      <div class="mono truncate" title="${d.name}">${d.name}</div>
      <div class="${ok?'c-green':'c-red'}" style="font-weight:700;font-family:monospace">${d.ready}/${d.desired}</div>
      <div class="mono truncate c-muted" title="${d.image}" style="font-size:11px">${d.image}</div>
    </div>`;
  }).join('');
}

function renderIncident(inv) {
  const card = document.getElementById('incidentCard');
  card.style.display = 'block';
  currentInv = inv;

  // Status badge
  const statusMap = {
    investigating: ['b-blue','🔍 Investigating'],
    awaiting_approval: ['b-yellow','⏳ Awaiting Approval'],
    approved: ['b-green','✅ Approved'],
    rejected: ['b-red','❌ Rejected'],
    blocked: ['b-yellow','🔒 Blocked'],
    executed: ['b-purple','⚡ Executed'],
    verified: ['b-green','✓ Healthy'],
    failed: ['b-red','✗ Verify Failed'],
  };
  const [sc, sl] = statusMap[inv.status] || ['b-muted', inv.status];
  document.getElementById('incStatus').className = 'badge ' + sc;
  document.getElementById('incStatus').textContent = sl;

  // Step states
  const statusStepMap = {
    investigating: 1, awaiting_approval: 5, approved: 5,
    rejected: 5, blocked: 4, executed: 6, verified: 6, failed: 6
  };
  const currentStep = statusStepMap[inv.status] || 1;
  for (let i = 1; i <= 6; i++) {
    const el = document.getElementById('step'+i);
    el.className = 'step-node';
    if (i < currentStep) el.classList.add('done');
    else if (i === currentStep) el.classList.add('active');
    if (inv.status === 'awaiting_approval' && i === 5) el.classList.add('waiting');
  }
  document.getElementById('stepBar').style.width = Math.max(0, (currentStep-1)/5*100) + '%';

  // Build all tabs
  buildEvidenceTab(inv);
  buildDiagnosisTab(inv);
  buildRunbookTab(inv);
  buildReasoningTab(inv);
  buildApprovalTab(inv);
  buildResultTab(inv);

  // Auto-show relevant tab
  if (inv.status === 'awaiting_approval') showTab('approval');
  else if (['verified','executed','failed'].includes(inv.status)) showTab('result');
  else if (inv.llm_reasoning) showTab('reasoning');
  else if (inv.runbook_hits && inv.runbook_hits.length) showTab('runbook');
  else if (inv.incident) showTab('diagnosis');
  else showTab('evidence');
}

function buildEvidenceTab(inv) {
  document.getElementById('tab-evidence').innerHTML = inv.evidence
    ? `<div style="margin-bottom:8px;font-size:12px;color:var(--muted)">
         Raw evidence collected from the live Kubernetes cluster via MCP tools
       </div>
       <pre class="evidence-box">${escHtml(inv.evidence)}</pre>`
    : '<div style="color:var(--muted);font-size:13px">Collecting evidence from cluster...</div>';
}

function buildDiagnosisTab(inv) {
  if (!inv.incident) {
    document.getElementById('tab-diagnosis').innerHTML =
      '<div style="color:var(--muted);font-size:13px">Waiting for SIE classification...</div>';
    return;
  }
  const rows = (inv.rankings || []).map(r => {
    const pct = Math.round(r.similarity * 100);
    const isTop = r.incident === inv.candidate;
    return `<div class="ranking-row">
      <span style="min-width:160px;font-weight:${isTop?700:400};color:${isTop?'var(--text)':'var(--muted)'}">${r.incident}</span>
      <div class="rank-bar-bg"><div class="rank-bar" style="width:${pct}%;background:${isTop?'var(--blue)':'var(--border)'}"></div></div>
      <span class="mono" style="min-width:50px;text-align:right;color:${isTop?'var(--blue)':'var(--muted)'}">${r.similarity}</span>
    </div>`;
  }).join('');

  document.getElementById('tab-diagnosis').innerHTML = `
    <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px">
      <span class="badge ${incidentColor(inv.incident)}" style="font-size:14px;padding:6px 16px">${inv.incident}</span>
      <div>
        <div style="font-size:13px;font-weight:600">Classified by SIE semantic embeddings</div>
        <div style="font-size:11px;color:var(--muted)">Cosine similarity: <strong style="color:var(--text)">${inv.similarity}</strong>
          · ${inv.accepted ? '<span style="color:var(--green)">✓ Accepted</span>' : '<span style="color:var(--red)">✗ Uncertain</span>'}</div>
      </div>
    </div>
    <div style="font-size:11px;color:var(--muted);margin-bottom:8px">Similarity scores vs all incident types:</div>
    ${rows}`;
}

function buildRunbookTab(inv) {
  if (!inv.runbook_hits || !inv.runbook_hits.length) {
    document.getElementById('tab-runbook').innerHTML =
      '<div style="color:var(--muted);font-size:13px">Waiting for runbook retrieval...</div>';
    return;
  }
  const hits = inv.runbook_hits.map(h => `
    <div class="runbook-hit">
      <div class="runbook-hit-title">📖 ${h.source} › ${h.title} <span style="color:var(--muted);font-weight:400">(similarity: ${h.similarity})</span></div>
      <div class="runbook-hit-snippet">${escHtml(h.snippet)}</div>
    </div>`).join('');
  document.getElementById('tab-runbook').innerHTML = `
    <div style="font-size:12px;color:var(--muted);margin-bottom:12px">
      Matching runbook sections retrieved by SIE semantic search
    </div>${hits}`;
}

function buildReasoningTab(inv) {
  if (!inv.llm_reasoning) {
    document.getElementById('tab-reasoning').innerHTML =
      '<div style="color:var(--muted);font-size:13px">Waiting for AI analysis...</div>';
    return;
  }
  document.getElementById('tab-reasoning').innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:12px">
      <span style="font-size:14px">🤖</span>
      <span style="font-size:12px;color:var(--muted)">Analysis by <strong style="color:var(--text)">Groq LLM</strong> — given the evidence, SIE classification and runbook sections above</span>
    </div>
    <div class="reasoning-box">${escHtml(inv.llm_reasoning)}</div>`;
}

function buildApprovalTab(inv) {
  const el = document.getElementById('tab-approval');

  if (inv.status === 'blocked') {
    const p = inv.proposal || {};
    el.innerHTML = `<div class="blocked-box">
      <div class="blocked-title">🔒 Automatic fix blocked — human action required</div>
      <div class="blocked-body">${escHtml(p.reason || 'This incident type requires a human decision before the agent can proceed.')}<br><br>
      <strong>What to do:</strong> ${escHtml(p.instruction || p.action || '')}</div>
    </div>
    ${inv.approval_phrase ? `
    <div style="margin-top:16px">
      <div style="font-size:13px;color:var(--muted);margin-bottom:12px">Optional: approve the limited safe action below</div>
      ${approvalButtons(inv)}
    </div>` : ''}`;
    return;
  }

  if (!inv.proposal || !inv.approval_phrase) {
    el.innerHTML = '<div style="color:var(--muted);font-size:13px">Waiting for agent to prepare proposal...</div>';
    return;
  }

  if (['approved','rejected','executed','verified','failed'].includes(inv.status)) {
    const done = inv.status === 'approved' || inv.status === 'executed' || inv.status === 'verified';
    el.innerHTML = `<div style="text-align:center;padding:20px">
      <div style="font-size:36px">${done?'✅':'❌'}</div>
      <div style="font-size:16px;font-weight:700;margin:8px 0">${done?'Approved':'Rejected'}</div>
      <div style="color:var(--muted);font-size:13px">Decision recorded. See Result tab.</div>
    </div>`;
    return;
  }

  const p = inv.proposal;
  el.innerHTML = `
    <div style="text-align:center;margin-bottom:16px">
      <div style="font-size:14px;font-weight:700;margin-bottom:4px">Review the proposed fix</div>
      <div style="font-size:12px;color:var(--muted)">The agent cannot change anything without your approval</div>
    </div>
    <div class="approval-proposal">
      ${Object.entries(p).filter(([k])=>!['node_resources','pod_requests'].includes(k)).map(([k,v])=>`
        <div class="approval-proposal-row">
          <span>${k.replace(/_/g,' ')}</span>
          <span>${escHtml(String(v))}</span>
        </div>`).join('')}
    </div>
    ${approvalButtons(inv)}`;
}

function approvalButtons(inv) {
  return `<div style="text-align:center">
    <button class="btn-approve" onclick="sendApproval('approved')">✅ Approve Fix</button>
    <button class="btn-reject"  onclick="sendApproval('rejected')">❌ Reject</button>
    <div style="margin-top:12px;font-size:11px;color:var(--muted)">
      Your decision is logged in the audit trail. The agent will only execute what you approve.
    </div>
  </div>`;
}

function buildResultTab(inv) {
  const el = document.getElementById('tab-result');
  if (!['executed','verified','failed','rejected','blocked'].includes(inv.status)) {
    el.innerHTML = '<div style="color:var(--muted);font-size:13px">Waiting for result...</div>';
    return;
  }
  if (inv.status === 'verified') {
    const v = inv.verification || {};
    const podList = (v.pods || []).filter(p=>p.ready).map(p=>
      `<div style="display:flex;align-items:center;gap:8px;padding:4px 0">
        <span class="badge b-green">● Ready</span>
        <span class="mono" style="font-size:11px">${p.name}</span>
      </div>`).join('');
    el.innerHTML = `<div class="result-box">
      <div class="result-icon">🎉</div>
      <div class="result-title c-green">Service Recovered</div>
      <div class="result-sub">The deployment is healthy. Kubernetes verified ${v.ready_pods||0}/${v.desired_replicas||0} pods ready.</div>
      <div style="margin-top:16px;text-align:left">${podList}</div>
    </div>`;
  } else if (inv.status === 'rejected') {
    el.innerHTML = `<div class="result-box">
      <div class="result-icon">🚫</div>
      <div class="result-title">Fix Rejected</div>
      <div class="result-sub">No changes were made to the cluster. The incident remains active.</div>
    </div>`;
  } else if (inv.status === 'failed') {
    const v = inv.verification || {};
    el.innerHTML = `<div class="result-box">
      <div class="result-icon">⚠️</div>
      <div class="result-title c-yellow">Applied but Not Yet Healthy</div>
      <div class="result-sub">The fix was applied but the deployment has not recovered within the timeout. Ready: ${v.ready_pods||0}/${v.desired_replicas||0}. Watch the pods panel.</div>
    </div>`;
  } else if (inv.status === 'executed') {
    el.innerHTML = `<div class="result-box">
      <div class="result-icon">⚡</div>
      <div class="result-title c-purple">Fix Applied</div>
      <div class="result-sub">Patch executed. Verifying deployment health...</div>
    </div>`;
  } else {
    el.innerHTML = `<div class="result-box">
      <div class="result-icon">🔒</div>
      <div class="result-title">Blocked</div>
      <div class="result-sub">The agent blocked this action. See the Approval tab for details.</div>
    </div>`;
  }
}

async function sendApproval(decision) {
  if (!currentInv || !currentInv.approval_phrase) return;
  const btn = document.querySelector('.btn-approve');
  if (btn) btn.disabled = true;
  await fetch('/api/approve', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({phrase: currentInv.approval_phrase, action: decision})
  });
  refresh();
}

function escHtml(s) {
  return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

refresh();
setInterval(refresh, 5000);
</script>
"""

# ── History page ──────────────────────────────────────────────────────────

HISTORY_HTML = COMMON_CSS + """
<nav>
  <div class="nav-brand">
    <div class="nav-logo">K</div>
    <div><div class="nav-title">KubeSRE</div><div class="nav-sub">AI Incident Agent</div></div>
  </div>
  <a href="/" class="nav-link">🏠 Dashboard</a>
  <a href="/history" class="nav-link active">📋 History</a>
  <a href="/stats" class="nav-link">📊 Stats</a>
  <div class="nav-right">
    <span class="ns-badge">sre-lab</span>
    <span class="update-time" id="upd">—</span>
  </div>
</nav>
<div class="page">
  <div class="page-title">Investigation History</div>
  <div class="page-sub">Every incident the agent detected and investigated — full details, reasoning, and outcome.</div>
  <div id="historyList"><div class="empty"><div class="empty-icon">🔄</div><div class="empty-text">Loading...</div></div></div>
</div>
<script>
function escHtml(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')}
const statusLabel = {
  investigating:'🔍 Investigating', awaiting_approval:'⏳ Awaiting Approval',
  approved:'✅ Approved', rejected:'❌ Rejected', blocked:'🔒 Blocked',
  executed:'⚡ Executed', verified:'✓ Verified', failed:'⚠️ Verify Failed'
};
const statusClass = {
  investigating:'b-blue', awaiting_approval:'b-yellow', approved:'b-green',
  rejected:'b-red', blocked:'b-yellow', executed:'b-purple', verified:'b-green', failed:'b-red'
};
const incClass = {CrashLoopBackOff:'b-red',OOMKilled:'b-red',ImagePullBackOff:'b-yellow',FailedScheduling:'b-yellow',Unknown:'b-muted'};

async function load() {
  document.getElementById('upd').textContent = 'Updated ' + new Date().toLocaleTimeString('en-US',{hour12:false});
  const invs = await fetch('/api/investigations').then(r=>r.json()).catch(()=>[]);
  const el = document.getElementById('historyList');
  if (!invs.length) {
    el.innerHTML = '<div class="empty"><div class="empty-icon">📭</div><div class="empty-text">No investigations yet. Run watch_loop.py and break something.</div></div>';
    return;
  }
  el.innerHTML = invs.map((inv,i) => `
    <div class="card" style="margin-bottom:16px">
      <div class="card-header" style="cursor:pointer" onclick="toggle(${i})">
        <div class="card-title">
          <span class="badge ${incClass[inv.incident]||'b-blue'}">${inv.incident||'Investigating...'}</span>
          <span class="mono" style="font-size:12px">${inv.pod}</span>
          <span style="color:var(--muted);font-size:11px;font-weight:400">deploy: ${inv.deployment||'?'}</span>
        </div>
        <div style="display:flex;align-items:center;gap:12px">
          <span class="badge ${statusClass[inv.status]||'b-muted'}">${statusLabel[inv.status]||inv.status}</span>
          <span style="color:var(--muted);font-size:11px">${new Date(inv.timestamp).toLocaleString()}</span>
          <span style="color:var(--muted)" id="arrow${i}">▼</span>
        </div>
      </div>
      <div class="card-body" id="detail${i}" style="display:none;padding:20px">

        <!-- SIE Classification -->
        ${inv.incident ? `<div style="margin-bottom:16px">
          <div style="font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px">SIE Classification</div>
          <div style="display:flex;align-items:center;gap:12px">
            <span class="badge ${incClass[inv.incident]||'b-blue'}" style="font-size:13px;padding:5px 14px">${inv.incident}</span>
            <span style="font-size:13px;color:var(--muted)">Similarity: <strong style="color:var(--text)">${inv.similarity}</strong></span>
            <span class="badge ${inv.accepted?'b-green':'b-red'}">${inv.accepted?'✓ Accepted':'✗ Uncertain'}</span>
          </div>
        </div>` : ''}

        <!-- Runbook -->
        ${inv.runbook_hits && inv.runbook_hits.length ? `<div style="margin-bottom:16px">
          <div style="font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px">Runbook Retrieved (SIE)</div>
          ${inv.runbook_hits.map(h=>`<div style="background:var(--surface2);border:1px solid var(--border);border-radius:7px;padding:10px 14px;margin-bottom:8px">
            <div style="font-size:12px;font-weight:600;color:var(--cyan)">${h.source} › ${h.title} <span style="color:var(--muted);font-weight:400">(${h.similarity})</span></div>
            <div style="font-size:11px;color:var(--muted);margin-top:4px">${escHtml(h.snippet)}</div>
          </div>`).join('')}
        </div>` : ''}

        <!-- LLM Reasoning -->
        ${inv.llm_reasoning ? `<div style="margin-bottom:16px">
          <div style="font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px">🤖 AI Reasoning (Groq)</div>
          <div style="background:var(--surface2);border:1px solid var(--border);border-radius:7px;padding:14px;font-size:13px;line-height:1.8;white-space:pre-wrap">${escHtml(inv.llm_reasoning)}</div>
        </div>` : ''}

        <!-- Proposal -->
        ${inv.proposal ? `<div style="margin-bottom:16px">
          <div style="font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px">Remediation Proposal</div>
          <div style="background:var(--surface2);border:1px solid var(--border);border-radius:7px;padding:14px">
            ${Object.entries(inv.proposal).filter(([k])=>!['node_resources','pod_requests'].includes(k)).map(([k,v])=>`
              <div class="info-row"><span class="info-label">${k.replace(/_/g,' ')}</span><span class="info-value">${escHtml(String(v))}</span></div>`).join('')}
          </div>
        </div>` : ''}

        <!-- Verification -->
        ${inv.verification ? `<div>
          <div style="font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px">Verification Result</div>
          <div style="background:var(--surface2);border:1px solid var(--border);border-radius:7px;padding:14px">
            <div class="info-row"><span class="info-label">Healthy</span><span class="info-value" style="color:${inv.verification.healthy?'var(--green)':'var(--red)'}">${inv.verification.healthy?'✓ Yes':'✗ No'}</span></div>
            <div class="info-row"><span class="info-label">Ready pods</span><span class="info-value">${inv.verification.ready_pods||0} / ${inv.verification.desired_replicas||0}</span></div>
          </div>
        </div>` : ''}

      </div>
    </div>`).join('');
}

function toggle(i) {
  const d = document.getElementById('detail'+i);
  const a = document.getElementById('arrow'+i);
  const open = d.style.display !== 'none';
  d.style.display = open ? 'none' : 'block';
  a.textContent = open ? '▼' : '▲';
}

load();
setInterval(load, 10000);
</script>
"""

# ── Stats page ────────────────────────────────────────────────────────────

STATS_HTML = COMMON_CSS + """
<nav>
  <div class="nav-brand">
    <div class="nav-logo">K</div>
    <div><div class="nav-title">KubeSRE</div><div class="nav-sub">AI Incident Agent</div></div>
  </div>
  <a href="/" class="nav-link">🏠 Dashboard</a>
  <a href="/history" class="nav-link">📋 History</a>
  <a href="/stats" class="nav-link active">📊 Stats</a>
  <div class="nav-right">
    <span class="ns-badge">sre-lab</span>
    <span class="update-time" id="upd">—</span>
  </div>
</nav>
<div class="page">
  <div class="page-title">Metrics &amp; Evaluation</div>
  <div class="page-sub">Agent performance: audit log totals and SIE vs keyword classifier comparison.</div>

  <div class="grid4" id="statGrid">
    <div class="stat"><div class="stat-label">Total Events</div><div class="stat-value c-blue" id="s-total">—</div><div class="stat-hint">audit log entries</div></div>
    <div class="stat"><div class="stat-label">Proposed</div><div class="stat-value c-orange" id="s-proposed">—</div><div class="stat-hint">remediations planned</div></div>
    <div class="stat"><div class="stat-label">Approved</div><div class="stat-value c-green" id="s-approved">—</div><div class="stat-hint">human approved</div></div>
    <div class="stat"><div class="stat-label">Rejected</div><div class="stat-value c-red" id="s-rejected">—</div><div class="stat-hint">human declined</div></div>
    <div class="stat"><div class="stat-label">Blocked</div><div class="stat-value c-yellow" id="s-blocked">—</div><div class="stat-hint">safety blocks</div></div>
    <div class="stat"><div class="stat-label">Executed</div><div class="stat-value c-purple" id="s-executed">—</div><div class="stat-hint">patches applied</div></div>
    <div class="stat"><div class="stat-label">Verified</div><div class="stat-value c-green" id="s-verified">—</div><div class="stat-hint">confirmed healthy</div></div>
    <div class="stat"><div class="stat-label">Failed</div><div class="stat-value c-red" id="s-failed">—</div><div class="stat-hint">unverified</div></div>
  </div>

  <!-- Classifier comparison -->
  <div class="card">
    <div class="card-header">
      <div class="card-title">🔬 SIE vs Keyword Classifier — 25-sample benchmark</div>
    </div>
    <div class="card-body" style="padding:20px">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
        <div>
          <div style="font-size:13px;font-weight:600;margin-bottom:12px;color:var(--blue)">SIE Embeddings (Snowflake Arctic)</div>
          <div class="info-row"><span class="info-label">Accuracy</span><span class="info-value c-green">0.960</span></div>
          <div class="info-row"><span class="info-label">Macro F1</span><span class="info-value c-green">0.960</span></div>
          <div class="info-row"><span class="info-label">OOMKilled F1</span><span class="info-value c-green">1.000</span></div>
          <div class="info-row"><span class="info-label">CrashLoopBackOff F1</span><span class="info-value c-green">1.000</span></div>
          <div class="info-row"><span class="info-label">FailedScheduling F1</span><span class="info-value c-green">0.909</span></div>
          <div class="info-row"><span class="info-label">Rejection rate</span><span class="info-value">0.000</span></div>
          <div class="info-row"><span class="info-label">Avg latency</span><span class="info-value">373 ms</span></div>
        </div>
        <div>
          <div style="font-size:13px;font-weight:600;margin-bottom:12px;color:var(--muted)">Keyword Baseline</div>
          <div class="info-row"><span class="info-label">Accuracy</span><span class="info-value c-red">0.800</span></div>
          <div class="info-row"><span class="info-label">Macro F1</span><span class="info-value c-red">0.733</span></div>
          <div class="info-row"><span class="info-label">OOMKilled F1</span><span class="info-value c-red">0.000</span></div>
          <div class="info-row"><span class="info-label">CrashLoopBackOff F1</span><span class="info-value c-yellow">0.667</span></div>
          <div class="info-row"><span class="info-label">FailedScheduling F1</span><span class="info-value c-green">1.000</span></div>
          <div class="info-row"><span class="info-label">Rejection rate</span><span class="info-value">0.000</span></div>
          <div class="info-row"><span class="info-label">Avg latency</span><span class="info-value">0.08 ms</span></div>
        </div>
      </div>
      <div style="margin-top:16px;padding:12px 16px;background:var(--surface2);border-radius:8px;font-size:12px;line-height:1.7;color:var(--muted)">
        <strong style="color:var(--text)">Key finding:</strong> Keyword matching scores 0.000 on OOMKilled because Kubernetes always wraps OOMKilled 
        inside a CrashLoopBackOff state — the keyword only appears in <code style="background:var(--border);padding:1px 5px;border-radius:3px">last_terminated_reason</code>, 
        not the visible container state. SIE embeddings recognise the semantic pattern correctly even when surface keywords are absent.
      </div>
    </div>
  </div>

  <!-- Audit log -->
  <div class="card">
    <div class="card-header">
      <div class="card-title">📋 Audit Log</div>
      <span style="font-size:11px;color:var(--muted)">newest first</span>
    </div>
    <div class="card-body">
      <div class="thead" style="grid-template-columns:150px 160px 1fr">
        <span>Time</span><span>Action</span><span>Details</span>
      </div>
      <div class="scroll h500" id="auditList">
        <div class="empty"><div class="empty-icon">🔄</div></div>
      </div>
    </div>
  </div>
</div>

<style>
.info-row{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border);font-size:13px}
.info-row:last-child{border-bottom:none}
.info-label{color:var(--muted)}
.info-value{font-weight:600;font-family:monospace;font-size:12px}
</style>
<script>
function escHtml(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')}
const actionStyle={
  REMEDIATION_PROPOSED:['b-orange','📋 Proposed'],
  REMEDIATION_APPROVED:['b-green','✅ Approved'],
  REMEDIATION_REJECTED:['b-red','❌ Rejected'],
  REMEDIATION_BLOCKED:['b-yellow','🔒 Blocked'],
  TOOL_BLOCKED:['b-yellow','🛡️ Tool Blocked'],
  REMEDIATION_EXECUTED:['b-purple','⚡ Executed'],
  REMEDIATION_VERIFIED:['b-green','✓ Verified'],
  REMEDIATION_VERIFICATION_FAILED:['b-red','✗ Failed'],
  delete_pending_pod:['b-blue','🗑️ Pod Deleted'],
  rolling_restart:['b-purple','🔄 Restart'],
};
function aDetail(r){
  const p=[];
  if(r.incident)p.push(`<strong>${r.incident}</strong>`);
  if(r.deployment)p.push(`deploy: <code>${r.deployment}</code>`);
  if(r.pod)p.push(`pod: <code>${r.pod.split('/').pop().split('-').slice(-2).join('-')}</code>`);
  if(r.current_image)p.push(`<code>${r.current_image}</code> → <code>${r.target_image}</code>`);
  if(r.current_memory_limit)p.push(`memory: <code>${r.current_memory_limit}</code> → <code>${r.proposed_memory_limit||r.new_memory_limit}</code>`);
  if(r.similarity)p.push(`sim: <code>${r.similarity}</code>`);
  if(r.healthy===true)p.push('<span style="color:var(--green)">✓ healthy</span>');
  if(r.healthy===false)p.push('<span style="color:var(--red)">✗ unhealthy</span>');
  if(r.reason&&r.action==='REMEDIATION_BLOCKED'){const s=r.reason.length>80?r.reason.slice(0,80)+'…':r.reason;p.push(`<span>${escHtml(s)}</span>`);}
  return p.join(' · ');
}
async function load(){
  document.getElementById('upd').textContent='Updated '+new Date().toLocaleTimeString('en-US',{hour12:false});
  const [s,audit]=await Promise.all([
    fetch('/api/stats').then(r=>r.json()).catch(()=>({})),
    fetch('/api/audit').then(r=>r.json()).catch(()=>[]),
  ]);
  ['total','proposed','approved','rejected','blocked','executed','verified','failed'].forEach(k=>{
    const el=document.getElementById('s-'+k); if(el)el.textContent=s[k]??'—';});
  const el=document.getElementById('auditList');
  if(!audit.length){el.innerHTML='<div class="empty"><div class="empty-icon">📭</div><div class="empty-text">No audit events yet</div></div>';return;}
  el.innerHTML=audit.map(r=>{
    const d=new Date(r.timestamp);
    const [cls,label]=actionStyle[r.action]||['b-muted',r.action];
    return`<div class="trow" style="grid-template-columns:150px 160px 1fr">
      <div class="mono" style="font-size:11px;color:var(--muted)">${d.toLocaleTimeString('en-US',{hour12:false})}<br>${d.toLocaleDateString('en-US',{month:'short',day:'numeric'})}</div>
      <div><span class="badge ${cls}">${label}</span></div>
      <div style="font-size:12px;color:var(--muted)">${aDetail(r)}</div>
    </div>`;}).join('');
}
load();setInterval(load,15000);
</script>
"""


@app.route("/")
def index():
    return render_template_string(MAIN_HTML)

@app.route("/history")
def history():
    return render_template_string(HISTORY_HTML)

@app.route("/stats")
def stats_page():
    return render_template_string(STATS_HTML)


if __name__ == "__main__":
    print("KubeSRE Dashboard  →  http://localhost:5001")
    print("  /          Main dashboard (live cluster + incident flow)")
    print("  /history   All past investigations")
    print("  /stats     Metrics and audit log")
    # Default unchanged (all interfaces). On a server set KUBESRE_HOST=127.0.0.1
    # and reach the dashboard through an SSH tunnel.
    app.run(host=os.environ.get("KUBESRE_HOST", "0.0.0.0"), port=5001,
            debug=False, threaded=True)
