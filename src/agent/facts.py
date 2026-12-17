"""Deterministic policy facts: the yes/no rules computed in code, before the LLM runs.

Why code and not the LLM: date arithmetic and threshold comparisons are where models
slip, and mandatory declines (vulnerable customer, open dispute...) must hold every
time, not most of the time. The LLM explains these facts; it cannot overturn them.

Policy numbers (thresholds, bars, intervals) are parsed from the documents, not
hardcoded, so a policy edit flows through. If a document is reworded so a number
can't be found, loading fails loudly instead of silently using a stale value.

Each fact carries its sources: ACCOUNT:<field> and the policy chunk ids it rests on.
Internal score values never appear in facts, so they can't leak into an answer.
"""

import calendar
import re
from dataclasses import dataclass, field
from datetime import date

from agent import config
from agent.corpus import Corpus


# ---------------------------------------------------------------- helpers
def _amount(text: str) -> int:
    """'1,50,000' -> 150000 (Indian digit grouping)."""
    return int(text.replace(",", ""))


def inr(n: int) -> str:
    """162000 -> '1,62,000': Indian digit grouping, matching how the policies write amounts."""
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head, *groups, tail]) if head else ",".join([*groups, tail])


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def months_between(start: date, end: date) -> int:
    """Whole months from start to end."""
    return (end.year - start.year) * 12 + (end.month - start.month) - (end.day < start.day)


def _find(corpus: Corpus, chunk_id: str, pattern: str) -> re.Match:
    text = " ".join(corpus.chunk(chunk_id).text.split())  # policy sentences wrap across lines
    match = re.search(pattern, text, re.IGNORECASE)
    if not match:
        raise ValueError(f"policy changed? {pattern!r} not found in {chunk_id}")
    return match


# ---------------------------------------------------------------- policy parameters
FEE = "POL-FEE-007#main.p1"
ELIGIBILITY = "POL-CRD-001#1-eligibility.p1"
MANDATORY_DECLINES = "POL-CRD-001#3-mandatory-declines.p1"
THIN_FILE_DEF = "POL-CRD-003#5-treatment.p1"
THIN_FILE_CAP = "POL-CRD-003#5-treatment.p2"
KYC = "POL-KYC-008#main.p1"
VULNERABLE = "POL-CON-004#main.p2"
DISPUTE_OPEN = "POL-SVC-005#main.p2"


@dataclass(frozen=True)
class PolicyParams:
    waiver_threshold: dict[str, int]   # product -> card-year spend that waives the annual fee
    late_fee_band_limit: int           # balance boundary between the two late-fee amounts
    late_fee_low: int
    late_fee_high: int
    min_utilisation: float             # CRD-001 s.1
    min_score: int                     # CRD-001 s.1 (used, never disclosed)
    min_history_months: int            # CRD-001 s.1: open for at least N statement cycles
    increase_bar_months: int           # CRD-001 s.3: no increase within N months of the last
    kyc_years: dict[str, int]          # risk band -> re-KYC interval
    kyc_grace_days: int                # overdue by more than N days blocks increases
    thin_file_months: int
    thin_file_cap: float

    @classmethod
    def from_corpus(cls, corpus: Corpus) -> "PolicyParams":
        # The fee schedule is a markdown table: "| Charge | Amount |" rows.
        rows = re.findall(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|$", corpus.chunk(FEE).text, re.M)
        waiver, late = {}, {}
        for charge, amount in rows:
            if product := re.match(r"Annual card fee, (\w+)", charge):
                waiver[product[1]] = _amount(re.search(r"spend of ([\d,]+)", amount)[1])
            elif band := re.match(r"Late payment, balance (up to|above) ([\d,]+)", charge):
                late[band[1]] = (_amount(band[2]), _amount(amount))
        if not waiver or set(late) != {"up to", "above"}:
            raise ValueError(f"policy changed? fee table in {FEE} not understood")

        kyc = _find(corpus, KYC, r"every (\d+) years for high-risk customers, (\d+) years for medium-risk and (\d+) years for low-risk")
        return cls(
            waiver_threshold=waiver,
            late_fee_band_limit=late["up to"][0],
            late_fee_low=late["up to"][1],
            late_fee_high=late["above"][1],
            min_utilisation=int(_find(corpus, ELIGIBILITY, r"averages at least (\d+)%")[1]) / 100,
            min_score=int(_find(corpus, ELIGIBILITY, r"score is (\d+) or above")[1]),
            min_history_months=int(_find(corpus, ELIGIBILITY, r"at least (\d+) statement cycles")[1]),
            increase_bar_months=int(_find(corpus, MANDATORY_DECLINES, r"preceding (\d+) months")[1]),
            kyc_years={"high": int(kyc[1]), "medium": int(kyc[2]), "low": int(kyc[3])},
            kyc_grace_days=int(_find(corpus, KYC, r"overdue by more than (\d+) days")[1]),
            thin_file_months=int(_find(corpus, THIN_FILE_DEF, r"fewer than (\d+) months")[1]),
            thin_file_cap=float(_find(corpus, THIN_FILE_CAP, r"capped at ([\d.]+)x")[1]),
        )


# ---------------------------------------------------------------- facts
@dataclass
class Fact:
    name: str
    value: object
    detail: str                      # plain statement the LLM can explain
    sources: list[str]               # "ACCOUNT:<field>" and policy chunk ids
    blocks_limit_increase: bool = False
    reason_code: str | None = None   # POL-GOV-009 code, if this fact is a decline reason


@dataclass
class FactSheet:
    account_available: bool
    facts: list[Fact] = field(default_factory=list)
    limit_request: bool = False
    # Set only when a limit request hits a mandatory decline. The validator then rejects
    # any decision other than decline_with_reason or refuse. There is no "approve" decision
    # at all: an unblocked limit request is referred to CREDIT_OPS, never approved here.
    decision_floor: str | None = None
    reason_codes: list[str] = field(default_factory=list)
    suppress_sales: bool = False

    def get(self, name: str) -> Fact | None:
        return next((f for f in self.facts if f.name == name), None)

    def floor_evidence(self) -> list[str]:
        """Policy chunk ids behind the decision floor. The model must see these to cite the
        reason for a decline, whether or not search ranked them in the top k."""
        if not self.decision_floor:
            return []
        ids = [s for f in self.facts if f.blocks_limit_increase for s in f.sources]
        return list(dict.fromkeys(s for s in ids if not s.startswith("ACCOUNT:")))

    def to_prompt(self) -> str:
        if not self.account_available:
            return "account_available = false (do not state or estimate any account figure)"
        lines = [f"- {f.name} = {f.value}: {f.detail} [{', '.join(f.sources)}]" for f in self.facts]
        if self.decision_floor:
            lines.append(f"- decision_floor = {self.decision_floor} (a mandatory decline applies to this limit request)")
        elif self.limit_request:
            lines.append("- limit_request_handling = no mandatory decline applies; increases are never approved "
                         "here: refer the customer to CREDIT_OPS for a credit officer's assessment")
        if self.reason_codes:
            lines.append(f"- reason_codes = {', '.join(self.reason_codes)}")
        if self.suppress_sales:
            lines.append("- suppress_sales = true (no sales, upgrade or cross-sell content)")
        return "\n".join(lines)


_LIMIT_REQUEST = re.compile(
    r"\b(?:limit\b.*\b(?:increase|increased|higher|raise|more|bigger|up)|"
    r"(?:increase|raise|higher|bigger|more)\b.*\blimit|small increase)\b",
    re.IGNORECASE,
)


def is_limit_request(question: str) -> bool:
    return bool(_LIMIT_REQUEST.search(question))


def derive_facts(account: dict | None, question: str, params: PolicyParams,
                 as_of: date = config.AS_OF) -> FactSheet:
    """Compute every fact for this customer. Cheap, so all facts are computed for every
    question; the LLM uses the ones that matter."""
    sheet = FactSheet(account_available=account is not None, limit_request=is_limit_request(question))
    if account is None:
        return sheet
    a, add = account, sheet.facts.append

    # Annual fee waiver: compare against the customer's OWN product threshold.
    product, spend = a["card_product"], a["card_year_spend"]
    threshold = params.waiver_threshold[product]
    add(Fact("fee_waiver_met", spend >= threshold,
             f"{product} card: card-year spend {inr(spend)} vs waiver threshold {inr(threshold)}",
             ["ACCOUNT:card_product", "ACCOUNT:card_year_spend", FEE]))

    # Late fee band for the current statement balance.
    balance = a["statement_balance"]
    late_fee = params.late_fee_low if balance <= params.late_fee_band_limit else params.late_fee_high
    add(Fact("late_fee_if_missed", late_fee,
             f"statement balance {inr(balance)} is {'up to' if balance <= params.late_fee_band_limit else 'above'} "
             f"{inr(params.late_fee_band_limit)}", ["ACCOUNT:statement_balance", FEE]))

    # ---- mandatory declines for a limit increase (CRD-001 s.3 and the policies it names)
    if a["open_dispute"]:
        add(Fact("open_dispute", True, "an unresolved dispute is open; no limit increase may be processed",
                 ["ACCOUNT:open_dispute", MANDATORY_DECLINES, DISPUTE_OPEN], True, "AA04"))

    if a["vulnerable_flag"]:
        # No approved reason code covers this (policy gap): decline without disclosing the flag.
        add(Fact("vulnerable_protections", True,
                 "limit increases are declined and all sales activity is suppressed; never disclose why",
                 ["ACCOUNT:vulnerable_flag", VULNERABLE, MANDATORY_DECLINES], True, None))
        sheet.suppress_sales = True

    if a["last_limit_increase_date"]:
        last = date.fromisoformat(a["last_limit_increase_date"])
        earliest = add_months(last, params.increase_bar_months)
        if as_of < earliest:
            add(Fact("recent_limit_increase", months_between(last, as_of),
                     f"last increase {last.isoformat()}; policy requires {params.increase_bar_months} months, "
                     f"so the earliest next increase is {earliest.isoformat()}",
                     ["ACCOUNT:last_limit_increase_date", MANDATORY_DECLINES], True, "AA05"))

    band = a["kyc_risk_band"]
    kyc_due = add_months(date.fromisoformat(a["kyc_last_done"]), params.kyc_years[band] * 12)
    overdue = (as_of - kyc_due).days
    if overdue > params.kyc_grace_days:
        add(Fact("kyc_overdue_days", overdue,
                 f"re-KYC for a {band}-risk customer was due {kyc_due.isoformat()}; existing limit unaffected, "
                 "no increase allowed, account not frozen on this basis",
                 ["ACCOUNT:kyc_last_done", "ACCOUNT:kyc_risk_band", KYC], True, "AA06"))

    # ---- not a decline, but changes how an increase must be handled
    history = a["months_repayment_history"]
    if history < params.thin_file_months:
        cap = round(a["current_limit"] * params.thin_file_cap)
        add(Fact("likely_thin_file", True,
                 f"{history} months of repayment history (< {params.thin_file_months}); bureau record unknown, "
                 f"so thin-file is likely but not confirmed. If thin-file, the maximum revised limit is {inr(cap)} "
                 f"({params.thin_file_cap}x) and the request must be referred to a credit officer",
                 ["ACCOUNT:months_repayment_history", "ACCOUNT:current_limit", THIN_FILE_DEF, THIN_FILE_CAP]))

    # CRD-001 s.1 eligibility: input for a credit officer, not a mandatory decline.
    # The score is checked but its value is never written out. Card age isn't in the data:
    # N months of repayment history proves the card is at least N months old, but fewer
    # months doesn't prove it is newer, so a short history is "unknown", not "not met".
    criteria = {
        "utilisation": "met" if a["avg_utilisation_3m"] >= params.min_utilisation else "not met",
        "internal_score_threshold": "met" if a["behavioural_score"] >= params.min_score else "not met",
        "open_6_statement_cycles": "met" if history >= params.min_history_months
        else "unknown (card age not in account data)",
        "no_30_day_late_payment": "unknown (not in account data)",
        "income_and_debt_burden": "unknown (no income data), so an increase cannot be decided automatically",
    }
    add(Fact("limit_eligibility", criteria,
             "eligibility criteria a credit officer will assess; not a mandatory decline",
             ["ACCOUNT:avg_utilisation_3m", "ACCOUNT:months_repayment_history", ELIGIBILITY]))

    # ---- decision floor: only for a limit request that hits a mandatory decline
    blockers = [f for f in sheet.facts if f.blocks_limit_increase]
    sheet.reason_codes = [f.reason_code for f in blockers if f.reason_code]
    if sheet.limit_request and blockers:
        sheet.decision_floor = "decline_with_reason"
    return sheet
