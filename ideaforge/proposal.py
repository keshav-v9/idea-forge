"""Evaluate an existing proposal (PDF) instead of brainstorming: the proposal becomes a one-idea session."""
from __future__ import annotations

import io
from pathlib import Path

from .config import Settings
from .llm import LLM
from .session import Idea, Session
from .util import extract_json

MAX_CHARS = 60_000  # roughly 15k tokens; longer proposals are cut so every council call stays affordable


def pdf_text(data: bytes | str | Path) -> str:
    """Extract the text of a PDF given its bytes or path. Raises RuntimeError if there is none."""
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as e:
        raise RuntimeError('Reading PDFs needs pypdf: pip install -e ".[pdf]"') from e
    source = io.BytesIO(data) if isinstance(data, bytes) else str(data)
    try:
        reader = PdfReader(source)
        text = "\n\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
    except (PdfReadError, OSError, ValueError) as e:
        raise RuntimeError(f"Could not read the PDF: {e}") from e
    if not text:
        raise RuntimeError("No text found in the PDF. Is it a scanned image? Export it with selectable text.")
    return text


def _summary_prompt(text: str) -> str:
    return f"""Below is a business or project proposal. Summarize it faithfully; do not judge or improve it.

PROPOSAL
{text}

Reply with only a JSON object with these string fields:
"title" (under 8 words), "pitch" (one sentence), "description" (2-4 sentences: what it is and how it works),
"customer" (who pays), "problem" (the problem it solves)."""


async def session_from_proposal(
    llm: LLM, settings: Settings, text: str, profile: str = "", filename: str = ""
) -> Session:
    """Build a session whose only idea is the proposal, picked and ready for run_council."""
    truncated = len(text) > MAX_CHARS
    body = text[:MAX_CHARS]
    reply = await llm.complete(settings.brainstorm_model, _summary_prompt(body), task="proposal")
    data = extract_json(reply or "")
    data = data if isinstance(data, dict) else {}
    fallback = Path(filename).stem.replace("_", " ").replace("-", " ") or "Uploaded proposal"
    field = lambda k, default="": str(data.get(k) or default).strip()  # noqa: E731
    brief = "FULL PROPOSAL TEXT" + (" (truncated)" if truncated else "") + f"\n\n{body}"
    idea = Idea(
        id=1,
        title=field("title", fallback),
        pitch=field("pitch", "Proposal uploaded for review."),
        description=field("description"),
        customer=field("customer"),
        problem=field("problem"),
        sources=[f"proposal: {filename}" if filename else "proposal"],
        brief=brief,
    )
    profile = profile.strip() or "No founder profile given. Judge the proposal on its own merits."
    return Session(profile=profile, ideas=[idea], picks=[1], proposal=filename or "proposal.pdf")
