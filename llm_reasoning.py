"""
Frontier LLM reasoning layer using Groq.

Role in the pipeline:
  evidence (from Kubernetes MCP)
      + SIE classification result
      + SIE runbook retrieval hits
        → Groq LLM (llama-3.3-70b-versatile)
          → plain-English diagnosis narrative
          → remediation recommendation
          → concise summary printed before the approval gate

The LLM does the interpretation and reasoning.
SIE does the cheap, fast surrounding work (classification + retrieval).
"""

import os
from dotenv import load_dotenv
from groq import Groq

load_dotenv()

_client = Groq(api_key=os.getenv("GROQ_API_KEY"))

MODEL = "openai/gpt-oss-120b"

SYSTEM_PROMPT = """\
You are an expert Kubernetes SRE assistant. You will be given:
1. Raw evidence collected from a Kubernetes pod (events, logs, container state)
2. An incident classification result from a semantic similarity model (SIE)
3. Relevant runbook sections retrieved for this evidence

Your job:
- Write a concise diagnosis: what broke, why, what the key evidence is
- Confirm or correct the incident type
- State clearly what the recommended fix is and why
- Flag anything unusual or uncertain

Be direct and brief. Use bullet points. No preamble.
Never invent evidence that isn't in the input.
If you are uncertain, say so explicitly.
"""


def build_prompt(evidence: str, diagnosis: dict, runbook_hits: list) -> str:
    lines = ["## Kubernetes Evidence\n", evidence, "\n"]

    lines.append("## SIE Classification Result\n")
    lines.append(f"- Incident type: {diagnosis.get('incident')}")
    lines.append(f"- Candidate: {diagnosis.get('candidate')}")
    lines.append(f"- Similarity score: {diagnosis.get('similarity')}")
    lines.append(f"- Accepted: {diagnosis.get('accepted')}")
    lines.append("\nSimilarity rankings:")
    for r in diagnosis.get("rankings", [])[:3]:
        lines.append(f"  {r['incident']}: {r['similarity']}")

    if runbook_hits:
        lines.append("\n## Retrieved Runbook Sections (SIE)\n")
        for hit in runbook_hits:
            lines.append(
                f"### {hit['source']} › {hit['title']} "
                f"(similarity {hit['similarity']})"
            )
            lines.append(hit["snippet"])

    return "\n".join(lines)


def reason(evidence: str, diagnosis: dict, runbook_hits: list) -> str:
    """
    Call the Groq LLM with the full context and return its diagnosis narrative.
    Returns the raw text response.
    """
    prompt = build_prompt(evidence, diagnosis, runbook_hits)

    response = _client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        temperature=0.1,   # low temperature — this is analysis, not creativity
        max_tokens=512,
    )

    return response.choices[0].message.content.strip()
