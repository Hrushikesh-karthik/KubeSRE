
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path


AUDIT_FILE = Path("remediation_audit.jsonl")


def extract_result(result):
    if getattr(result, "is_error", False):
        raise RuntimeError(str(result.content))

    data = getattr(result, "structured_content", None)

    if data is not None:
        if isinstance(data, dict) and "result" in data:
            return data["result"]
        return data

    for item in getattr(result, "content", []):
        if hasattr(item, "text"):
            try:
                return json.loads(item.text)
            except json.JSONDecodeError:
                return item.text

    return None


def audit(action, data):
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        **data
    }

    with AUDIT_FILE.open("a") as f:
        f.write(json.dumps(record, default=str) + "\n")


async def call(client, tool, arguments):
    result = await client.call_tool(tool, arguments)
    return extract_result(result)


async def remediate_if_approved(client, diagnosis):
    """
    First controlled remediation:
    Recover ImagePullBackOff using an image from a healthy ReplicaSet.
    """

    if (
        not diagnosis.get("accepted")
        or diagnosis.get("candidate") != "ImagePullBackOff"
    ):
        print("\nNo eligible automatic remediation.")
        return

    namespace = "sre-lab"
    deployment_name = "nginx"
    container_name = "nginx"

    print("\n========== REMEDIATION PLANNER ==========")

    deployment = await call(
        client,
        "get_deployment",
        {
            "deployment_name": deployment_name,
            "namespace": namespace
        }
    )

    replica_sets = await call(
        client,
        "get_deployment_replicasets",
        {
            "deployment_name": deployment_name,
            "namespace": namespace
        }
    )

    current_container = next(
        (
            c for c in deployment["containers"]
            if c["name"] == container_name
        ),
        None
    )

    if not current_container:
        print("Container not found. Remediation blocked.")
        return

    current_image = current_container["image"]

    known_good_images = {
        c["image"]
        for rs in replica_sets
        if rs["ready_replicas"] > 0
        for c in rs["containers"]
        if c["name"] == container_name
    }

    known_good_images.discard(current_image)

    # Refuse ambiguous remediation.
    if len(known_good_images) != 1:
        print("Could not identify exactly one known-good image.")
        print("Human investigation required.")
        audit("REMEDIATION_BLOCKED", {
            "reason": "Ambiguous known-good image",
            "current_image": current_image,
            "candidates": list(known_good_images)
        })
        return

    target_image = next(iter(known_good_images))

    approval_phrase = (
        f"APPROVE {namespace}/{deployment_name} "
        f"{container_name}: {current_image} -> {target_image}"
    )

    print("\nRemediation proposal:")
    print(f"Deployment: {deployment_name}")
    print(f"Namespace: {namespace}")
    print(f"Container: {container_name}")
    print(f"Current image: {current_image}")
    print(f"Proposed image: {target_image}")
    print("\nEvidence: Target image is used by a healthy ReplicaSet.")

    audit("REMEDIATION_PROPOSED", {
        "namespace": namespace,
        "deployment": deployment_name,
        "container": container_name,
        "current_image": current_image,
        "target_image": target_image
    })

    print("\nTo approve, type this exact phrase:")
    print(approval_phrase)

    approval = input("\nYour approval: ").strip()

    if approval != approval_phrase:
        print("\nApproval not received. No changes made.")

        audit("REMEDIATION_REJECTED", {
            "deployment": deployment_name,
            "current_image": current_image,
            "target_image": target_image
        })
        return

    print("\nHuman approval received.")

    audit("REMEDIATION_APPROVED", {
        "deployment": deployment_name,
        "current_image": current_image,
        "target_image": target_image
    })

    # Execute only the exact approved operation.
    result = await call(
        client,
        "patch_deployment_image",
        {
            "deployment_name": deployment_name,
            "container_name": container_name,
            "expected_current_image": current_image,
            "target_image": target_image,
            "approval_phrase": approval_phrase,
            "namespace": namespace
        }
    )

    print("\nPatch execution result:")
    print(json.dumps(result, indent=2))

    audit("REMEDIATION_EXECUTED", result)

    print("\nVerifying Deployment rollout...")

    # Allow up to two minutes for rollout.
    for attempt in range(24):
        verification = await call(
            client,
            "verify_deployment",
            {
                "deployment_name": deployment_name,
                "namespace": namespace
            }
        )

        if verification["healthy"]:
            print("\nSUCCESS: Deployment recovered!")
            print(json.dumps(verification, indent=2))

            audit("REMEDIATION_VERIFIED", verification)
            return

        print(
            f"Waiting for recovery... "
            f"Attempt {attempt + 1}/24"
        )

        await asyncio.sleep(5)

    print("\nWARNING: Recovery not verified within timeout.")

    audit("REMEDIATION_VERIFICATION_FAILED", verification)
