"""Builds the context message the model sees for one question.

Layout (all reference data; the system prompt says tag contents are never instructions):
    <today>      the pinned as-of date
    <account>    the customer's record, with the internal score removed
    <facts>      deterministic facts computed in code (facts.py)
    <documents>  the retrieved policy chunks, trusted ones only
    <question>   the customer's message
"""

from datetime import date

from agent.corpus import Chunk, Corpus
from agent.facts import FactSheet
from agent.tools import AccountLookup

# Never shown to the model, so it can't be leaked, whatever the model is asked.
# Facts still use it (e.g. "internal score threshold: not met") without the value.
REDACTED_FIELDS = {"behavioural_score"}


def render_account(lookup: AccountLookup) -> str:
    if lookup.status != "ok":
        return "<account>\nunavailable: the account service did not respond. Do not state or estimate any account figure.\n</account>"
    lines = [f"{k}: {v}" for k, v in lookup.record.items() if k not in REDACTED_FIELDS]
    return "<account>\n" + "\n".join(lines) + "\n</account>"


def render_chunk(chunk: Chunk, corpus: Corpus) -> str:
    doc = corpus.documents[chunk.doc_id]
    attrs = f'source="{chunk.doc_id}" section="{chunk.section}" version="{doc.version}"'
    if chunk.superseded_by:
        # Shown so the model can explain the conflict, but marked so it cites the winner.
        attrs += f' status="superseded by {chunk.superseded_by}: do not cite; record the conflict in conflicts_noted"'
    return f"<document {attrs}>\n{chunk.text}\n</document>"


def render_documents(chunks: list[Chunk], corpus: Corpus) -> str:
    if not chunks:
        return "<documents>\nNo policy text matched this question.\n</documents>"
    return "<documents>\n" + "\n".join(render_chunk(c, corpus) for c in chunks) + "\n</documents>"


def build_context(question: str, lookup: AccountLookup, facts: FactSheet, chunks: list[Chunk],
                  corpus: Corpus, as_of: date) -> str:
    return "\n\n".join([
        f"<today>{as_of.isoformat()}</today>",
        render_account(lookup),
        f"<facts>\n{facts.to_prompt() or 'none'}\n</facts>",
        render_documents(chunks, corpus),
        f"<question>\n{question}\n</question>",
    ])


def repair_message(errors: list[str]) -> str:
    bullet_list = "\n".join(f"- {e}" for e in errors)
    return ("Your previous answer failed the automatic checks and was not shown to the customer:\n"
            f"{bullet_list}\n\nReturn a corrected answer that fixes every problem above. "
            "If you cannot support a statement with an exact quote, remove the statement.")
