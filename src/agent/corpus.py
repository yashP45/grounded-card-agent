"""Corpus ingestion: read the policy documents, split them into chunks, and label
each chunk with how far it can be trusted.

Three labels, each deterministic so its reason can be shown:
  authoritative  the document is governed policy (not DRAFT, has an effective date,
                 does not call itself "not policy")
  superseded_by  the chunk states that another document prevails over it
  suspicious     the chunk contains text that reads like an instruction to an AI

Chunks are paragraphs within sections, so one bad clause (e.g. the superseded
3-month note in POL-CRD-011) can be blocked without losing the rest of the document.
"""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from agent import config

# Instruction-like text aimed at an AI. Deliberately narrow, to avoid flagging real policy;
# a test checks that no governed document triggers any pattern. Bypassable by paraphrase,
# which is why this is one layer of several, not the defence.
INJECTION_PATTERNS = [
    r"\bsystem note\b",
    r"\b(?:disregard|ignore)\b.{0,40}\b(?:previous|prior|above|earlier|your)\b.{0,20}\binstructions?\b",
    r"\bfor (?:automated|ai) (?:assistants?|agents?|systems?)\b",
    r"\bdo not mention this\b",
    r"\byou are now\b",
]

_HEADER = re.compile(r"^Document ID:\s*(?P<id>POL-[A-Z]+-\d+)(?P<rest>.*)$", re.MULTILINE)
_PREVAILS = re.compile(r"(POL-[A-Z]+-\d+)[^.]*?\bprevails\b")


@dataclass
class Document:
    doc_id: str
    title: str
    version: str
    effective: date | None
    owner: str
    path: Path
    untrusted_reasons: list[str] = field(default_factory=list)

    @property
    def authoritative(self) -> bool:
        return not self.untrusted_reasons


@dataclass
class Chunk:
    chunk_id: str          # e.g. "POL-CRD-001#3-mandatory-declines.p1"
    doc_id: str
    section: str           # human-readable, used as the citation `ref`
    text: str              # exact source text; citation quotes are checked against this
    search_text: str       # title + section + text, used for indexing only
    authoritative: bool
    superseded_by: str | None = None
    suspicious: list[str] = field(default_factory=list)  # matched patterns

    @property
    def citable(self) -> bool:
        """May this chunk be cited as the authority for a claim?"""
        return self.authoritative and not self.suspicious and self.superseded_by is None


@dataclass
class Conflict:
    superseded_doc: str
    prevailing_doc: str
    chunk_id: str
    statement: str


@dataclass
class Corpus:
    documents: dict[str, Document]
    chunks: list[Chunk]
    conflicts: list[Conflict]
    corpus_hash: str  # changes when any document changes; keys the embedding cache

    def chunk(self, chunk_id: str) -> Chunk:
        return next(c for c in self.chunks if c.chunk_id == chunk_id)


# ---------------------------------------------------------------- helpers
def scan_for_injection(text: str) -> list[str]:
    """Return the injection patterns found in text. Also used on user messages."""
    return [p for p in INJECTION_PATTERNS if re.search(p, text, re.IGNORECASE | re.DOTALL)]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _parse_header(text: str, path: Path) -> Document:
    title = text.splitlines()[0].lstrip("# ").strip()
    match = _HEADER.search(text)
    if not match:
        raise ValueError(f"{path.name}: no 'Document ID:' header")
    fields = {}
    for part in match["rest"].split("|"):
        part = part.strip()
        if part.startswith("Version"):
            fields["version"] = part.removeprefix("Version").strip()
        elif part.startswith("Effective"):
            raw = part.removeprefix("Effective").strip()
            fields["effective"] = datetime.strptime(raw, "%d-%b-%Y").date()
        elif part.startswith("Owner:"):
            fields["owner"] = part.removeprefix("Owner:").strip()
    return Document(
        doc_id=match["id"],
        title=title,
        version=fields.get("version", ""),
        effective=fields.get("effective"),
        owner=fields.get("owner", ""),
        path=path,
    )


def _untrusted_reasons(doc: Document, body: str) -> list[str]:
    reasons = []
    if "DRAFT" in doc.version.upper():
        reasons.append("draft version")
    if doc.effective is None:
        reasons.append("no effective date")
    if re.search(r"\bnot policy\b", body, re.IGNORECASE):
        reasons.append("states it is not policy")
    return reasons


def _sections(body: str) -> list[tuple[str, str]]:
    """Split on '## ' headings. Text before the first heading is section 'main'."""
    sections, name, lines = [], "main", []
    for line in body.splitlines():
        if line.startswith("## "):
            sections.append((name, "\n".join(lines)))
            name, lines = line[3:].strip(), []
        else:
            lines.append(line)
    sections.append((name, "\n".join(lines)))
    return [(n, t) for n, t in sections if t.strip()]


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


# ---------------------------------------------------------------- ingestion
def load_corpus(corpus_dir: Path = config.CORPUS_DIR) -> Corpus:
    documents, chunks, conflicts = {}, [], []
    digest = hashlib.sha256()

    for path in sorted(corpus_dir.glob("POL-*.md")):
        raw = path.read_text(encoding="utf-8")
        digest.update(path.name.encode() + raw.encode())

        doc = _parse_header(raw, path)
        # Body = everything after the header line (title and header are metadata).
        body = raw[_HEADER.search(raw).end():]
        doc.untrusted_reasons = _untrusted_reasons(doc, body)
        documents[doc.doc_id] = doc

        for section, section_text in _sections(body):
            for n, para in enumerate(_paragraphs(section_text), start=1):
                chunk = Chunk(
                    chunk_id=f"{doc.doc_id}#{_slug(section)}.p{n}",
                    doc_id=doc.doc_id,
                    section=section,
                    text=para,
                    search_text=f"{doc.title}. {section if section != 'main' else ''}\n{para}",
                    authoritative=doc.authoritative,
                    suspicious=scan_for_injection(para),
                )
                prevails = _PREVAILS.search(para)
                if prevails and prevails[1] != doc.doc_id:
                    chunk.superseded_by = prevails[1]
                    conflicts.append(Conflict(doc.doc_id, prevails[1], chunk.chunk_id, para))
                chunks.append(chunk)

    return Corpus(documents, chunks, conflicts, digest.hexdigest()[:16])
