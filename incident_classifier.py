
import os
import numpy as np
from dotenv import load_dotenv
from sie_sdk import SIEClient
from sie_sdk.types import Item

load_dotenv()

MODEL = "Snowflake/snowflake-arctic-embed-l-v2.0"

client = SIEClient(
    "https://api.superlinked.com",
    api_key=os.getenv("SIE_API_KEY")
)

INCIDENTS = {
    "ImagePullBackOff": """
        Kubernetes cannot pull a container image.
        The image name or tag may be invalid.
        Events show ErrImagePull or ImagePullBackOff.
    """,

    "CrashLoopBackOff": """
        A Kubernetes container repeatedly starts and crashes.
        The application process exits unexpectedly.
        Kubernetes repeatedly restarts the container.
    """,

    "OOMKilled": """
        A Kubernetes container was terminated because it
        exceeded its available memory limit.
    """,

    "Pending": """
        A Kubernetes pod remains pending and cannot start.
        It may be waiting for scheduling or resources.
    """,

    "FailedScheduling": """
        Kubernetes cannot schedule a pod onto a node.
        Possible causes include insufficient CPU, memory
        or node constraints.
    """
}


def get_embedding(text):
    result = client.encode(
        MODEL,
        [Item(text=text)]
    )
    return np.asarray(result[0]["dense"], dtype=float)


# Generate reference embeddings only once
REFERENCE_EMBEDDINGS = {
    name: get_embedding(description)
    for name, description in INCIDENTS.items()
}


def classify_incident(evidence):

    incident_vector = get_embedding(evidence)

    scores = {}

    for name, reference_vector in REFERENCE_EMBEDDINGS.items():

        similarity = np.dot(
            incident_vector,
            reference_vector
        ) / (
            np.linalg.norm(incident_vector)
            * np.linalg.norm(reference_vector)
        )

        scores[name] = float(similarity)

    ranked = sorted(
        scores.items(),
        key=lambda item: item[1],
        reverse=True
    )

    best_name, best_score = ranked[0]

    # Conservative initial acceptance threshold.
    # This must be calibrated using a validation dataset.
    accepted = best_score >= 0.55

    return {
        "incident": best_name if accepted else "Unknown",
        "candidate": best_name,
        "similarity": round(best_score, 4),
        "accepted": accepted,
        "rankings": [
            {
                "incident": name,
                "similarity": round(score, 4)
            }
            for name, score in ranked
        ]
    }
