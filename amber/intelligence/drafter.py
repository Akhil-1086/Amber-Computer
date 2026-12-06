"""Source-cited construction follow-up drafts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class FactCitation:
    key: str
    value: str | int
    source: str


@dataclass(frozen=True)
class ChaserDraft:
    status: str
    recipient: str
    subject: str
    body: str
    tone: str
    follow_up_round: int
    facts_used: tuple[FactCitation, ...]
    needs_human: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["facts_used"] = [asdict(fact) for fact in self.facts_used]
        return result


_ROUND_TONE = {
    1: ("courteous", "Could you please share an update on"),
    2: ("direct", "Please send an update on"),
}


def draft_chaser(
    recipient: str,
    item: str,
    due_date: str,
    days_late: int,
    required_date: str,
    previous_contact: str | None,
    *,
    follow_up_round: int = 1,
    fact_sources: Mapping[str, str],
) -> ChaserDraft:
    """Draft a chaser using only cited supplied facts.

    Rounds one and two produce progressively more direct drafts. Round three
    and later are handed to a person before any escalation message is drafted.
    ``fact_sources`` maps used input names to data references such as
    ``submittals.csv:14``. Every factual sentence carries its own citations.
    """
    if not recipient.strip():
        raise ValueError("recipient must not be empty")
    if not item.strip():
        raise ValueError("item must not be empty")
    if isinstance(days_late, bool) or not isinstance(days_late, int) or days_late < 0:
        raise ValueError("days_late must be a non-negative integer")
    if isinstance(follow_up_round, bool) or not isinstance(follow_up_round, int) or follow_up_round < 1:
        raise ValueError("follow_up_round must be a positive integer")

    if follow_up_round >= 3:
        return ChaserDraft(
            status="needs_human",
            recipient=recipient,
            subject="",
            body="",
            tone="escalation",
            follow_up_round=follow_up_round,
            facts_used=(),
            needs_human=True,
            reason="Escalation requires a person to review and approve the next communication.",
        )

    values: list[tuple[str, str | int]] = [
        ("item", item),
        ("due_date", due_date),
        ("days_late", days_late),
        ("required_date", required_date),
    ]
    if previous_contact:
        values.append(("previous_contact", previous_contact))

    missing_sources = [key for key, _ in values if not str(fact_sources.get(key, "")).strip()]
    if missing_sources:
        return ChaserDraft(
            status="needs_human",
            recipient=recipient,
            subject="",
            body="",
            tone=_ROUND_TONE[follow_up_round][0],
            follow_up_round=follow_up_round,
            facts_used=(),
            needs_human=True,
            reason="Missing source reference(s) for: " + ", ".join(missing_sources),
        )

    facts = tuple(
        FactCitation(key=key, value=value, source=str(fact_sources[key]))
        for key, value in values
    )
    tone, opening = _ROUND_TONE[follow_up_round]
    by_key = {fact.key: fact for fact in facts}
    clauses = [
        f"{opening} {by_key['item'].value}. (Source: {by_key['item'].source})",
        f"Our record shows it was due {by_key['due_date'].value} and is {by_key['days_late'].value} calendar days late. "
        f"(Sources: {by_key['due_date'].source}; {by_key['days_late'].source})",
        f"The required-on-site date is {by_key['required_date'].value}. (Source: {by_key['required_date'].source})",
    ]
    if "previous_contact" in by_key:
        fact = by_key["previous_contact"]
        clauses.append(f"Our previous contact was {fact.value}. (Source: {fact.source})")
    closing = "Thank you."
    if follow_up_round == 2:
        closing = "Please reply as soon as possible."
    body = "Hello,\n\n" + "\n\n".join(clauses) + "\n\n" + closing
    return ChaserDraft(
        status="drafted",
        recipient=recipient,
        subject="Submittal follow-up",
        body=body,
        tone=tone,
        follow_up_round=follow_up_round,
        facts_used=facts,
    )
