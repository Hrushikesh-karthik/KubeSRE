"""
Runbook retrieval using SIE dense embeddings.

Each runbook is split into sections (## headings). Every section is
embedded once at startup. At query time the evidence string is embedded
and the top-k most similar sections are returned.

This is the second SIE capability in the KubeSRE agent alongside the
incident classifier, demonstrating SIE embeddings for both classification
and retrieval.
"""

import os
import re
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from sie_sdk import SIEClient
from sie_sdk.types import Item

load_dotenv()

MODEL = "Snowflake/snowflake-arctic-embed-l-v2.0"

_client = SIEClient(
    "https://api.superlinked.com",
    api_key=os.getenv("SIE_API_KEY"),
)

RUNBOOK_DIR = Path(__file__).parent / "runbooks"


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def _split_sections(text: str, source: str) -> list[dict]:
    """
    Split a markdown runbook into sections on ## headings.
    Returns a list of dicts with keys: title, body, source, full_text.
    """
    # Match ## headings (not ###)
    pattern = re.compile(r"^(## .+)$", re.MULTILINE)
    positions = [m.start() for m in pattern.finditer(text)]

    if not positions:
        return [{"title": source, "body": text, "source": source, "full_text": text}]

    sections = []
    for i, pos in enumerate(positions):
        end = positions[i + 1] if i + 1 < len(positions) else len(text)
        chunk = text[pos:end].strip()
        heading_end = chunk.index("\n") if "\n" in chunk else len(chunk)
        title = chunk[:heading_end].lstrip("# ").strip()
        body = chunk[heading_end:].strip()
        sections.append({
            "title": title,
            "body": body,
            "source": source,
            "full_text": chunk,
        })

    return sections


# ---------------------------------------------------------------------------
# Index built once at import time
# ---------------------------------------------------------------------------

class RunbookIndex:
    def __init__(self):
        self.chunks: list[dict] = []
        self.embeddings: np.ndarray | None = None
        self._build()

    def _embed_batch(self, texts: list[str]) -> np.ndarray:
        items = [Item(text=t) for t in texts]
        results = _client.encode(MODEL, items)
        return np.array([r["dense"] for r in results], dtype=float)

    def _build(self):
        all_chunks = []

        for path in sorted(RUNBOOK_DIR.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            source = path.stem  # e.g. "crashloopbackoff"
            sections = _split_sections(text, source)
            all_chunks.extend(sections)

        if not all_chunks:
            return

        # Build a retrieval-optimised text for each chunk:
        # title + first 400 chars of body gives enough signal without
        # padding the embedding with boilerplate.
        retrieval_texts = [
            f"{c['title']}\n{c['body'][:400]}" for c in all_chunks
        ]

        self.chunks = all_chunks
        self.embeddings = self._embed_batch(retrieval_texts)
        # L2-normalise once so dot product == cosine similarity
        norms = np.linalg.norm(self.embeddings, axis=1, keepdims=True)
        self.embeddings = self.embeddings / np.maximum(norms, 1e-10)

    def retrieve(self, evidence: str, top_k: int = 2) -> list[dict]:
        """
        Return the top_k runbook sections most similar to the evidence.
        Each result dict has: title, source, similarity, snippet.
        """
        if self.embeddings is None or len(self.chunks) == 0:
            return []

        result = _client.encode(MODEL, [Item(text=evidence)])
        query_vec = np.array(result[0]["dense"], dtype=float)
        norm = np.linalg.norm(query_vec)
        if norm > 0:
            query_vec = query_vec / norm

        scores = self.embeddings @ query_vec
        top_indices = np.argsort(scores)[::-1][:top_k]

        hits = []
        for idx in top_indices:
            chunk = self.chunks[idx]
            # First 300 chars of body as a readable snippet
            snippet = chunk["body"][:300].replace("\n", " ").strip()
            if len(chunk["body"]) > 300:
                snippet += "…"
            hits.append({
                "title": chunk["title"],
                "source": chunk["source"],
                "similarity": round(float(scores[idx]), 4),
                "snippet": snippet,
                "full_text": chunk["full_text"],
            })

        return hits


# Single shared index — built once when this module is first imported.
# The embedding calls happen here, before any investigation runs.
print("Loading runbook index (SIE embeddings)...")
INDEX = RunbookIndex()
print(f"Runbook index ready: {len(INDEX.chunks)} sections across {len(list(RUNBOOK_DIR.glob('*.md')))} runbooks.")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def retrieve_runbook(evidence: str, top_k: int = 2) -> list[dict]:
    """
    Retrieve the top_k runbook sections most relevant to the evidence.
    Call after classify_incident to surface the matching runbook context.
    """
    return INDEX.retrieve(evidence, top_k=top_k)


def retrieve_for_incident(incident_name: str, top_k: int = 1) -> list[dict]:
    """
    Retrieve the top runbook sections for a known incident type.
    Uses the incident name as the query so the retrieval is fast and
    deterministic — this is the 'past incident' lookup path.
    """
    query = f"Kubernetes {incident_name} runbook diagnosis remediation"
    return INDEX.retrieve(query, top_k=top_k)
