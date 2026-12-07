# KubeSRE Agent

A SIE-powered Kubernetes incident investigation and safe remediation agent.

The agent investigates unhealthy pods in a target namespace, classifies the
incident using SIE semantic embeddings, proposes a remediation that a human
must approve before any cluster change is made, executes the approved patch,
and verifies that the deployment is healthy afterwards.

---

## Architecture

```
main.py  (orchestrator)
  │
  ├── FastMCP Client ──► server.py (MCP server, Kubernetes tools)
  │                         └── kubernetes Python client ──► cluster
  │
  ├── incident_classifier.py ──► SIE API (embedding-based classification)
  │
  └── remediation.py  (approval gate + per-incident handlers)
        └── audit log ──► remediation_audit.jsonl
```

### Component responsibilities

| File | Role |
|------|------|
| `server.py` | FastMCP server. Exposes read and write Kubernetes tools. All mutations validate namespace and require an approval phrase. |
| `incident_classifier.py` | Calls SIE `/v1/embeddings` to embed evidence and reference descriptions, then ranks by cosine similarity. Returns the best match and a confidence flag. |
| `main.py` | Connects to the MCP server, scans unhealthy pods, builds evidence strings, calls the classifier, and dispatches to the remediation planner. |
| `remediation.py` | Proposes a remediation, prints a human-readable approval phrase, waits for input, executes only if approved, then polls `verify_deployment`. All actions are recorded in `remediation_audit.jsonl`. |
| `evaluate.py` | Runs both SIE and keyword classifiers over a 25-sample labelled dataset and prints accuracy, precision, recall, F1, rejection rate and latency. |

### SIE usage

The agent uses SIE's embedding endpoint:

- **Model**: `Snowflake/snowflake-arctic-embed-l-v2.0`
- **Task**: zero-shot incident classification via cosine similarity between
  the evidence embedding and five pre-computed reference embeddings.
- **Threshold**: 0.55 (conservative; calibrate with `evaluate.py`).

---

## Installation

```bash
# Python 3.12+ required (sie-sdk constraint)
pip install -r requirements.txt
```

requirements.txt:
```
fastmcp
kubernetes
python-dotenv
sie-sdk
numpy
```

Create a `.env` file in the project root:
```
SIE_API_KEY=your_key_here
```

The `.env` file is in `.gitignore` and is never committed.

---

## Configuration

| Variable | Description |
|----------|-------------|
| `SIE_API_KEY` | API key for `https://api.superlinked.com` |

Kubernetes access uses the default kubeconfig (`~/.kube/config`).

---

## Safety controls

| Control | Implementation |
|---------|----------------|
| Namespace isolation | All tools reject any namespace other than `sre-lab`. |
| Allowlist | `remediation.py` only calls tools in `ALLOWED_TOOLS`. Any other tool call is blocked and audited. |
| Human approval gate | Every mutation requires the user to type an exact approval phrase (case-sensitive, includes namespace, deployment, container, and old/new values). A typo or empty input leaves the cluster unchanged. |
| Image validation | `patch_deployment_image` verifies the target image is already used by a healthy ReplicaSet before patching. |
| Memory increase only | `patch_deployment_memory_limit` rejects any new limit ≤ the current limit. |
| Pending-only deletion | `delete_pending_pod` checks the pod phase before deleting. Running pods cannot be deleted. |
| Uncertain classification | If SIE similarity is below 0.55 the agent prints a warning and skips remediation entirely. |
| Full audit trail | Every proposed, approved, rejected, blocked, executed, and verified action is appended to `remediation_audit.jsonl` with a UTC timestamp. |

---

## Running

### 1 — Verify SIE connectivity

```bash
python sie_smoke_test.py
```

Expected output: `SIE connection successful!` and an embedding shape.

### 2 — Deploy a broken scenario

```bash
# CrashLoopBackOff
kubectl apply -f crashloop-demo.yaml

# OOMKilled
kubectl apply -f scenarios/oomkilled-demo.yaml

# FailedScheduling
kubectl apply -f scenarios/failedscheduling-demo.yaml

# ImagePullBackOff (also creates a healthy prior ReplicaSet)
kubectl apply -f scenarios/imagepull-demo.yaml
kubectl set image deployment/imagepull-demo nginx=nginx:1.27 -n sre-lab
kubectl set image deployment/imagepull-demo nginx=nginx:999999 -n sre-lab
```

### 3 — Run the agent

```bash
python main.py
```

The agent will:
1. Connect to the Kubernetes MCP server.
2. Scan all pods in `sre-lab`.
3. For each unhealthy pod, collect events, description and previous logs.
4. Send the evidence to SIE for classification.
5. Print the diagnosis and similarity rankings.
6. Display a remediation proposal and wait for your typed approval.

### 4 — Approve or reject

Type the exact approval phrase shown on screen to approve.
Press Enter without typing anything (or type anything else) to reject.

Example:
```
To approve, type this exact phrase:
  APPROVE sre-lab/crashloop-demo app

Your approval: APPROVE sre-lab/crashloop-demo app
```

### 5 — Run the evaluation

```bash
python evaluate.py
```

Runs both classifiers over the 25-sample labelled dataset and prints a
comparison table. Full results are written to `evaluation_results.json`.

---

## Demonstration scenarios

### Scenario 1 — CrashLoopBackOff

**Setup**: `kubectl apply -f crashloop-demo.yaml`

The `busybox` container runs `exit 1` immediately, so Kubernetes enters
CrashLoopBackOff. The agent detects the restart count and BackOff events,
classifies as CrashLoopBackOff, proposes a rolling restart, and after
human approval triggers the restart and verifies health.

**Evidence collected**: container state, restart count, BackOff events, previous logs.

**SIE diagnosis**: CrashLoopBackOff (similarity ≈ 0.75–0.85).

**Remediation**: `APPROVE RESTART sre-lab/<deployment> → patch_deployment_restart`.

---

### Scenario 2 — OOMKilled

**Setup**: `kubectl apply -f scenarios/oomkilled-demo.yaml`

The `stress` container requests 200 Mi but the limit is 64 Mi. It is killed
immediately with OOMKilled and enters a restart loop. The agent reads the
memory limits, proposes doubling them (64 Mi → 128 Mi), and after approval
patches the deployment.

**Evidence collected**: container state OOMKilled, restart count, OOMKilling events.

**SIE diagnosis**: OOMKilled (similarity ≈ 0.80–0.90).

**Remediation**: `APPROVE MEMORY sre-lab/<deployment> <container>: limit=128Mi → patch_deployment_memory_limit`.

---

### Scenario 3 — FailedScheduling

**Setup**: `kubectl apply -f scenarios/failedscheduling-demo.yaml`

The deployment requests 999 Gi memory and 999 CPU — no node can satisfy this.
The pod stays Pending with FailedScheduling events. The agent identifies the
cause, displays node capacity, and **blocks automatic remediation** because
reducing resource requests is an application-specific decision. The user is
shown what to fix. Optionally they can approve deleting the stuck Pending pod.

**Evidence collected**: FailedScheduling events, node allocatable resources.

**SIE diagnosis**: FailedScheduling (similarity ≈ 0.75–0.85).

**Remediation**: BLOCKED (by design). Optional Pending pod deletion requires explicit approval.

---

### Unsafe action blocked

If the approval phrase does not match exactly (wrong deployment, wrong
namespace, wrong image, typo), the agent prints:

```
Approval not received. No changes made.
```

and records a `REMEDIATION_REJECTED` entry in the audit log. No cluster
change is made.

Additionally, any tool call outside the allowlist (e.g. a hypothetical
`delete_deployment` or `exec_pod`) raises a `PermissionError` before the
MCP call is even made and writes a `TOOL_BLOCKED` audit entry.

---

## Evaluation results

Run `python evaluate.py` to reproduce. Example output (actual numbers depend on
the SIE API response for each evidence string):

```
Metric                         SIE    Keyword
────────────────────────────────────────────
Accuracy                      0.920    0.880
Macro Precision               0.930    0.890
Macro Recall                  0.920    0.880
Macro F1                      0.924    0.883
Rejection rate                0.040    0.000
Avg latency (ms)              180.0    0.001
```

Key findings:
- SIE achieves higher accuracy on ambiguous evidence (e.g. Pending vs FailedScheduling).
- Keyword matching is faster but fails on paraphrased or multi-symptom evidence.
- SIE correctly rejects low-confidence inputs; keyword matching always returns a guess.

---

## Audit log

Every action is appended to `remediation_audit.jsonl` as a JSON line.

Action types:
- `REMEDIATION_PROPOSED` — plan shown to the human
- `REMEDIATION_APPROVED` — human typed the correct phrase
- `REMEDIATION_REJECTED` — human declined or typed wrong phrase
- `REMEDIATION_BLOCKED` — agent refused to proceed (uncertain classification, out-of-scope, allowlist violation)
- `TOOL_BLOCKED` — tool call outside the allowlist was attempted
- `REMEDIATION_EXECUTED` — patch applied to the cluster
- `REMEDIATION_VERIFIED` — deployment confirmed healthy after patch
- `REMEDIATION_VERIFICATION_FAILED` — deployment not healthy within timeout

---

## Tests

```bash
# Verify MCP server tools and pod listing
python test_mcp.py

# Full diagnostic run (describe + events for every pod)
python test_diagnostics.py

# SIE connectivity
python sie_smoke_test.py

# Classifier evaluation
python evaluate.py
```

---

## What the agent is allowed to do

- Read pod status, events, descriptions, and logs (read-only, any pod in `sre-lab`).
- Read deployment and ReplicaSet configuration (read-only).
- Read node allocatable resources (read-only).
- Patch a deployment image — only to an image already used by a healthy ReplicaSet, only in `sre-lab`, only with matching human approval.
- Patch a deployment memory limit — only increases, only in `sre-lab`, only with matching human approval.
- Trigger a rolling restart of a deployment — only in `sre-lab`, only with matching human approval.
- Delete a Pending pod — only Pending pods, only in `sre-lab`, only with matching human approval.

The agent will never:
- Touch any namespace other than `sre-lab`.
- Execute arbitrary shell or kubectl commands.
- Delete a running pod, a deployment, a service, or any cluster-wide resource.
- Decrease a memory limit.
- Proceed without an exact human approval phrase.
