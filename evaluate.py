"""
SIE classification vs keyword-baseline evaluation.

Runs both classifiers over the same labelled dataset, prints a comparison
table, and writes results to evaluation_results.json.

Usage:
    python evaluate.py
"""

import json
import re
import time
import time as _time
from pathlib import Path

from incident_classifier import classify_incident

# ---------------------------------------------------------------------------
# Labelled test dataset
# 5 samples per class = 25 total
# Evidence strings are written to resemble real Kubernetes output
# ---------------------------------------------------------------------------

DATASET = [
    # ── CrashLoopBackOff ────────────────────────────────────────────────────
    {
        "label": "CrashLoopBackOff",
        "evidence": (
            "Pod name: crashloop-demo-6f8d9b-xk2p\n"
            "Namespace: sre-lab\n"
            "Pod phase: Running\n"
            "Container: app\n"
            "Container state: CrashLoopBackOff\n"
            "Restart count: 8\n"
            "Event reason: BackOff\n"
            "Event message: Back-off restarting failed container\n"
            "Previous container logs:\n"
            "Simulating application startup failure\n"
        ),
    },
    {
        "label": "CrashLoopBackOff",
        "evidence": (
            "Pod phase: Running\n"
            "Container state: CrashLoopBackOff\n"
            "Container message: container process exited with error code 1\n"
            "Restart count: 15\n"
            "Event reason: BackOff\n"
            "Event message: Back-off restarting failed container app in pod worker\n"
        ),
    },
    {
        "label": "CrashLoopBackOff",
        "evidence": (
            "Container state: CrashLoopBackOff\n"
            "Restart count: 23\n"
            "Previous logs: panic: runtime error: index out of range\n"
            "Event reason: BackOff\n"
        ),
    },
    {
        "label": "CrashLoopBackOff",
        "evidence": (
            "Pod phase: Running\n"
            "Container: web\n"
            "Container state: CrashLoopBackOff\n"
            "Restart count: 5\n"
            "Event message: container web is crashing repeatedly\n"
            "Logs: ERROR: failed to connect to database\n"
        ),
    },
    {
        "label": "CrashLoopBackOff",
        "evidence": (
            "Container state: CrashLoopBackOff\n"
            "Restart count: 31\n"
            "Pod reason: Error\n"
            "Event reason: BackOff\n"
            "Event message: Back-off restarting failed container\n"
            "Logs: address already in use\n"
        ),
    },
    # ── ImagePullBackOff ─────────────────────────────────────────────────────
    {
        "label": "ImagePullBackOff",
        "evidence": (
            "Pod phase: Pending\n"
            "Container state: ImagePullBackOff\n"
            "Container message: Back-off pulling image nginx:nonexistent\n"
            "Event reason: Failed\n"
            "Event message: Failed to pull image nginx:nonexistent: "
            "rpc error: code = NotFound\n"
        ),
    },
    {
        "label": "ImagePullBackOff",
        "evidence": (
            "Container state: ErrImagePull\n"
            "Event reason: Failed\n"
            "Event message: Failed to pull image myapp:v9.9.9: "
            "manifest unknown\n"
        ),
    },
    {
        "label": "ImagePullBackOff",
        "evidence": (
            "Container state: ImagePullBackOff\n"
            "Event message: Back-off pulling image ghcr.io/org/app:missing-tag\n"
            "Event reason: BackOff\n"
        ),
    },
    {
        "label": "ImagePullBackOff",
        "evidence": (
            "Pod phase: Pending\n"
            "Container: nginx\n"
            "Container state: ImagePullBackOff\n"
            "Container message: Back-off pulling image nginx:999999\n"
            "Event type: Warning\n"
            "Event reason: Failed\n"
            "Event message: Error response from daemon: manifest for nginx:999999 not found\n"
        ),
    },
    {
        "label": "ImagePullBackOff",
        "evidence": (
            "Container state: ImagePullBackOff\n"
            "Event message: failed to pull and unpack image: "
            "failed to resolve reference: unexpected status code 404\n"
        ),
    },
    # ── OOMKilled ────────────────────────────────────────────────────────────
    {
        "label": "OOMKilled",
        "evidence": (
            "Container state: CrashLoopBackOff\n"
            "Last termination reason: OOMKilled\n"
            "Last termination exit code: 137\n"
            "Restart count: 3\n"
            "Event reason: OOMKilling\n"
            "Event message: Memory limit reached. Container app was killed.\n"
        ),
    },
    {
        "label": "OOMKilled",
        "evidence": (
            "Pod phase: Running\n"
            "Container state: CrashLoopBackOff\n"
            "Last termination reason: OOMKilled\n"
            "Last termination exit code: 137\n"
            "Restart count: 7\n"
            "Previous logs: fatal error: runtime: out of memory\n"
            "Event message: OOMKilled\n"
        ),
    },
    {
        "label": "OOMKilled",
        "evidence": (
            "Container state: CrashLoopBackOff\n"
            "Last termination reason: OOMKilled\n"
            "Memory limit: 64Mi\n"
            "Memory usage at time of kill: 63.9Mi\n"
            "Event reason: SystemOOM\n"
            "Logs: Killed process due to out of memory\n"
        ),
    },
    {
        "label": "OOMKilled",
        "evidence": (
            "Container: stress\n"
            "Container state: CrashLoopBackOff\n"
            "Last termination reason: OOMKilled\n"
            "Last termination exit code: 137\n"
            "Restart count: 2\n"
            "Event message: Container stress exceeded memory limit and was killed\n"
        ),
    },
    {
        "label": "OOMKilled",
        "evidence": (
            "Pod phase: Running\n"
            "Container state: CrashLoopBackOff\n"
            "Last termination reason: OOMKilled\n"
            "Restart count: 12\n"
            "Event reason: OOMKilling\n"
            "Logs: java.lang.OutOfMemoryError: Java heap space\n"
        ),
    },
    # ── Pending ───────────────────────────────────────────────────────────────
    {
        "label": "Pending",
        "evidence": (
            "Pod phase: Pending\n"
            "Container state: Waiting\n"
            "Event reason: Pulling\n"
            "Event message: Pulling image nginx:1.27\n"
        ),
    },
    {
        "label": "Pending",
        "evidence": (
            "Pod phase: Pending\n"
            "Event reason: Scheduled\n"
            "Event message: Successfully assigned sre-lab/app to node01\n"
            "Container state: ContainerCreating\n"
        ),
    },
    {
        "label": "Pending",
        "evidence": (
            "Pod phase: Pending\n"
            "Container state: Waiting\n"
            "Container message: waiting for PersistentVolumeClaim to be bound\n"
        ),
    },
    {
        "label": "Pending",
        "evidence": (
            "Pod phase: Pending\n"
            "Event message: pod waiting to be scheduled\n"
            "Container state: Waiting\n"
        ),
    },
    {
        "label": "Pending",
        "evidence": (
            "Pod phase: Pending\n"
            "Container: init-container\n"
            "Container state: Init:0/1\n"
            "Event message: pod initializing\n"
        ),
    },
    # ── FailedScheduling ─────────────────────────────────────────────────────
    {
        "label": "FailedScheduling",
        "evidence": (
            "Pod phase: Pending\n"
            "Event reason: FailedScheduling\n"
            "Event message: 0/1 nodes are available: "
            "1 Insufficient memory.\n"
        ),
    },
    {
        "label": "FailedScheduling",
        "evidence": (
            "Pod phase: Pending\n"
            "Event reason: FailedScheduling\n"
            "Event message: 0/1 nodes are available: "
            "1 Insufficient cpu.\n"
        ),
    },
    {
        "label": "FailedScheduling",
        "evidence": (
            "Pod phase: Pending\n"
            "Container state: Waiting\n"
            "Event reason: FailedScheduling\n"
            "Event message: 0/3 nodes are available: "
            "3 node(s) had taint that the pod didn't tolerate.\n"
        ),
    },
    {
        "label": "FailedScheduling",
        "evidence": (
            "Pod phase: Pending\n"
            "Event reason: FailedScheduling\n"
            "Event message: 0/1 nodes are available: "
            "1 node(s) didn't match Pod's node affinity/selector.\n"
        ),
    },
    {
        "label": "FailedScheduling",
        "evidence": (
            "Pod phase: Pending\n"
            "Event reason: FailedScheduling\n"
            "Event message: 0/2 nodes are available: "
            "2 Insufficient memory. "
            "Memory requested: 999Gi, allocatable: 15Gi.\n"
        ),
    },
]

CLASSES = [
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "OOMKilled",
    "Pending",
    "FailedScheduling",
]


# ---------------------------------------------------------------------------
# Keyword baseline classifier
# ---------------------------------------------------------------------------

KEYWORD_RULES = {
    "CrashLoopBackOff": [
        r"CrashLoopBackOff",
        r"Back-off restarting failed container",
        r"restarting.*failed",
    ],
    "ImagePullBackOff": [
        r"ImagePullBackOff",
        r"ErrImagePull",
        r"Back-off pulling image",
        r"failed to pull.*image",
        r"manifest.*not found",
        r"manifest unknown",
    ],
    "OOMKilled": [
        r"OOMKilled",
        r"OOMKilling",
        r"out of memory",
        r"OutOfMemory",
        r"memory limit",
        r"SystemOOM",
    ],
    "FailedScheduling": [
        r"FailedScheduling",
        r"Insufficient memory",
        r"Insufficient cpu",
        r"nodes are available",
        r"node\(s\) had taint",
        r"node affinity",
    ],
    "Pending": [
        r"Pod phase: Pending",
        r"ContainerCreating",
        r"Init:",
        r"pod.*waiting",
    ],
}

# Apply rules in priority order: more specific first
KEYWORD_PRIORITY = [
    "CrashLoopBackOff",
    "ImagePullBackOff",
    "OOMKilled",
    "FailedScheduling",
    "Pending",
]


def keyword_classify(evidence):
    for incident in KEYWORD_PRIORITY:
        patterns = KEYWORD_RULES[incident]
        for pattern in patterns:
            if re.search(pattern, evidence, re.IGNORECASE):
                return incident
    return "Unknown"


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def compute_metrics(predictions, labels, classes):
    """Compute per-class and macro precision, recall, F1."""
    metrics = {}
    for cls in classes:
        tp = sum(p == cls and l == cls for p, l in zip(predictions, labels))
        fp = sum(p == cls and l != cls for p, l in zip(predictions, labels))
        fn = sum(p != cls and l == cls for p, l in zip(predictions, labels))
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (
            2 * precision * recall / (precision + recall)
            if (precision + recall) > 0
            else 0.0
        )
        metrics[cls] = {
            "tp": tp, "fp": fp, "fn": fn,
            "precision": round(precision, 3),
            "recall": round(recall, 3),
            "f1": round(f1, 3),
        }
    # Macro averages
    macro_p = sum(m["precision"] for m in metrics.values()) / len(classes)
    macro_r = sum(m["recall"] for m in metrics.values()) / len(classes)
    macro_f1 = sum(m["f1"] for m in metrics.values()) / len(classes)
    metrics["MACRO"] = {
        "precision": round(macro_p, 3),
        "recall": round(macro_r, 3),
        "f1": round(macro_f1, 3),
    }
    return metrics


# ---------------------------------------------------------------------------
# Main evaluation loop
# ---------------------------------------------------------------------------

def run_evaluation():
    print("=" * 60)
    print("KubeSRE Classifier Evaluation")
    print(f"Dataset: {len(DATASET)} labelled samples, {len(CLASSES)} classes")
    print("=" * 60)

    labels = [d["label"] for d in DATASET]

    # ── Runbook index warm-up (already built at import, just measure) ──────
    from runbook_retriever import INDEX, retrieve_runbook
    print(f"\nRunbook index: {len(INDEX.chunks)} sections loaded.")

    # Time one retrieval as a representative sample
    import time as _time
    sample_evidence = DATASET[0]["evidence"]
    t0 = _time.perf_counter()
    sample_hits = retrieve_runbook(sample_evidence, top_k=1)
    retrieval_ms = (_time.perf_counter() - t0) * 1000
    if sample_hits:
        print(
            f"Sample retrieval ({retrieval_ms:.0f}ms): "
            f"{sample_hits[0]['source']} › {sample_hits[0]['title']} "
            f"(sim={sample_hits[0]['similarity']:.4f})"
        )

    # ── SIE classifier ────────────────────────────────────────────────────
    print("\nRunning SIE classifier...")
    sie_predictions = []
    sie_latencies = []
    sie_similarities = []
    sie_rejections = 0

    for i, item in enumerate(DATASET):
        t0 = time.perf_counter()
        result = classify_incident(item["evidence"])
        elapsed = time.perf_counter() - t0

        sie_latencies.append(elapsed)
        sie_similarities.append(result["similarity"])

        if not result["accepted"]:
            sie_rejections += 1
            # For metric purposes count rejection as "Unknown"
            sie_predictions.append("Unknown")
        else:
            sie_predictions.append(result["incident"])

        status = "✓" if sie_predictions[-1] == labels[i] else "✗"
        print(
            f"  [{i+1:2d}] {status} label={labels[i]:<20} "
            f"pred={sie_predictions[-1]:<20} "
            f"sim={result['similarity']:.4f} "
            f"({elapsed*1000:.0f}ms)"
        )

    # ── Keyword baseline ──────────────────────────────────────────────────
    print("\nRunning keyword baseline...")
    kw_predictions = []
    kw_latencies = []
    kw_rejections = 0

    for i, item in enumerate(DATASET):
        t0 = time.perf_counter()
        pred = keyword_classify(item["evidence"])
        elapsed = time.perf_counter() - t0

        kw_latencies.append(elapsed)
        kw_predictions.append(pred)
        if pred == "Unknown":
            kw_rejections += 1

        status = "✓" if pred == labels[i] else "✗"
        print(
            f"  [{i+1:2d}] {status} label={labels[i]:<20} "
            f"pred={pred:<20} "
            f"({elapsed*1000:.2f}ms)"
        )

    # ── Accuracy ──────────────────────────────────────────────────────────
    total = len(DATASET)
    sie_correct = sum(p == l for p, l in zip(sie_predictions, labels))
    kw_correct = sum(p == l for p, l in zip(kw_predictions, labels))

    sie_acc = sie_correct / total
    kw_acc = kw_correct / total

    # ── Metrics ───────────────────────────────────────────────────────────
    sie_metrics = compute_metrics(sie_predictions, labels, CLASSES)
    kw_metrics = compute_metrics(kw_predictions, labels, CLASSES)

    # ── Runbook retrieval accuracy ────────────────────────────────────────
    print("\nMeasuring runbook retrieval accuracy (top-1)...")
    # Map source filename to the incident label it covers
    SOURCE_TO_LABEL = {
        "crashloopbackoff": "CrashLoopBackOff",
        "imagepullbackoff": "ImagePullBackOff",
        "oomkilled":        "OOMKilled",
        "pending":          "Pending",
        "failedscheduling": "FailedScheduling",
    }
    retrieval_correct = 0
    retrieval_latencies = []
    for item in DATASET:
        t0 = _time.perf_counter()
        hits = retrieve_runbook(item["evidence"], top_k=1)
        retrieval_latencies.append(_time.perf_counter() - t0)
        if hits:
            predicted_label = SOURCE_TO_LABEL.get(hits[0]["source"], "Unknown")
            if predicted_label == item["label"]:
                retrieval_correct += 1
    retrieval_acc = retrieval_correct / total
    avg_retrieval_ms = sum(retrieval_latencies) / total * 1000

    # ── Print comparison table ────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("RESULTS SUMMARY")
    print("=" * 60)
    print(f"\n{'Metric':<30} {'SIE':>10} {'Keyword':>10} {'Retrieval':>10}")
    print("-" * 62)
    print(f"{'Accuracy':<30} {sie_acc:>10.3f} {kw_acc:>10.3f} {retrieval_acc:>10.3f}")
    print(f"{'Macro Precision':<30} {sie_metrics['MACRO']['precision']:>10.3f} {kw_metrics['MACRO']['precision']:>10.3f} {'—':>10}")
    print(f"{'Macro Recall':<30} {sie_metrics['MACRO']['recall']:>10.3f} {kw_metrics['MACRO']['recall']:>10.3f} {'—':>10}")
    print(f"{'Macro F1':<30} {sie_metrics['MACRO']['f1']:>10.3f} {kw_metrics['MACRO']['f1']:>10.3f} {'—':>10}")
    print(f"{'Rejection rate':<30} {sie_rejections/total:>10.3f} {kw_rejections/total:>10.3f} {'—':>10}")
    print(f"{'Avg latency (ms)':<30} {sum(sie_latencies)/total*1000:>10.1f} {sum(kw_latencies)/total*1000:>10.3f} {avg_retrieval_ms:>10.1f}")

    print("\nPer-class F1:")
    print(f"  {'Class':<22} {'SIE F1':>8} {'KW F1':>8}")
    print("  " + "-" * 40)
    for cls in CLASSES:
        print(
            f"  {cls:<22} {sie_metrics[cls]['f1']:>8.3f} "
            f"{kw_metrics[cls]['f1']:>8.3f}"
        )

    # ── Save results ──────────────────────────────────────────────────────
    output = {
        "dataset_size": total,
        "classes": CLASSES,
        "sie": {
            "accuracy": round(sie_acc, 4),
            "rejection_rate": round(sie_rejections / total, 4),
            "avg_latency_ms": round(sum(sie_latencies) / total * 1000, 2),
            "macro": sie_metrics["MACRO"],
            "per_class": {k: v for k, v in sie_metrics.items() if k != "MACRO"},
            "predictions": sie_predictions,
        },
        "keyword": {
            "accuracy": round(kw_acc, 4),
            "rejection_rate": round(kw_rejections / total, 4),
            "avg_latency_ms": round(sum(kw_latencies) / total * 1000, 4),
            "macro": kw_metrics["MACRO"],
            "per_class": {k: v for k, v in kw_metrics.items() if k != "MACRO"},
            "predictions": kw_predictions,
        },
        "runbook_retrieval": {
            "top1_accuracy": round(retrieval_acc, 4),
            "avg_latency_ms": round(avg_retrieval_ms, 2),
        },
        "labels": labels,
    }

    out_path = Path("evaluation_results.json")
    out_path.write_text(json.dumps(output, indent=2))
    print(f"\nFull results written to {out_path}")

    return output


if __name__ == "__main__":
    run_evaluation()
