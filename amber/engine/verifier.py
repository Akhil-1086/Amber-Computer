"""Verify draft facts and citations against synthetic project records."""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from email.utils import getaddresses
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from amber.config import AppConfig, load_config
from amber.tools.common import default_data_dir
from amber.tools.data_loader import load_sample_data


class DraftToVerify(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    record_ids: list[str] = Field(default_factory=list)
    source_refs: list[str] = Field(default_factory=list)
    recipient: str = Field(min_length=1)
    subject: str = ""
    body: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class VerificationCheck(BaseModel):
    name: str
    status: Literal["pass", "fail"]
    reason: str


class VerificationReport(BaseModel):
    status: Literal["pass", "fail", "needs_human"]
    checks: list[VerificationCheck]

    @property
    def passed(self) -> bool:
        return self.status == "pass"


class Verifier:
    _identifier_pattern = re.compile(r"\b[A-Z]{2,5}-\d{3}\b")
    _iso_date_pattern = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
    _ambiguous_date_pattern = re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b")
    _named_date_pattern = re.compile(
        r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
        r"\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b|"
        r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|"
        r"Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|"
        r"Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{4}\b",
        re.IGNORECASE,
    )
    _relative_date_pattern = re.compile(
        r"\b(?:today|tomorrow|yesterday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b",
        re.IGNORECASE,
    )
    _number_pattern = re.compile(r"(?<![\w])\d+(?:[.,]\d+)*(?![\w])")

    _price_promise_patterns = (
        re.compile(r"(?:[$₹]\s*\d|\b(?:USD|INR)\s*\d)", re.IGNORECASE),
        re.compile(
            r"\b(?:we|our company|our team|we'll)\s+(?:will|shall|can|agree to|commit to)"
            r"\s+.{0,100}\b(?:price|pricing|cost|fee|payment|discount|budget)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:price|pricing|cost|fee|payment|discount|budget)\b.{0,60}"
            r"\b(?:will be|will remain|won't change|will not change|is fixed|is guaranteed)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:price|pricing|cost|fee|payment|discount|budget)\b.{0,60}"
            r"\b(?:fixed|guaranteed|capped|reduced|waived|included|unchanged)\b",
            re.IGNORECASE,
        ),
    )
    _scope_promise_pattern = re.compile(
        r"\b(?:we|our company|our team|we'll)\s+(?:will|shall|can|agree to|commit to)"
        r"\s+.{0,100}\b(?:scope|work|provide|perform|complete|include|deliver|cover|add)\b|"
        r"\b(?:our scope includes|scope includes|included in our scope|we include the work)\b",
        re.IGNORECASE,
    )
    _acceptance_promise_pattern = re.compile(
        r"\b(?:we\s+(?:accept|approve|authorize|agree to accept)|"
        r"we'll accept|we will accept|we approve|we hereby accept|"
        r"(?:is|are) accepted|accepted as approved)\b",
        re.IGNORECASE,
    )

    def __init__(self, data_dir: str | Path | None = None, config: AppConfig | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.config = config or load_config()
        self.data = load_sample_data(self.data_dir)
        self._record_vendor = self._build_record_vendor_map()
        self._known_ids = self._collect_known_ids()

    def _collect_known_ids(self) -> set[str]:
        known: set[str] = set()
        for table, key in (
            ("submittals", "submittal_id"),
            ("vendors", "vendor_id"),
            ("schedule", "activity_id"),
            ("purchase_orders", "po_id"),
            ("deliveries", "delivery_id"),
            ("mailbox", "id"),
        ):
            known.update(str(row[key]) for row in self.data[table] if row.get(key))
        return known

    def _build_record_vendor_map(self) -> dict[str, str]:
        result: dict[str, str] = {}
        submittal_vendor = {
            str(row["submittal_id"]): str(row["vendor_id"])
            for row in self.data["submittals"]
        }
        result.update(submittal_vendor)
        result.update({str(row["po_id"]): str(row["vendor_id"]) for row in self.data["purchase_orders"]})
        result.update({str(row["vendor_id"]): str(row["vendor_id"]) for row in self.data["vendors"]})
        for row in self.data["schedule"]:
            vendor_id = submittal_vendor.get(str(row["submittal_id"]))
            if vendor_id:
                result[str(row["activity_id"])] = vendor_id
        po_vendor = {str(row["po_id"]): str(row["vendor_id"]) for row in self.data["purchase_orders"]}
        for delivery in self.data["deliveries"]:
            vendor_id = po_vendor.get(str(delivery["po_id"]))
            if vendor_id:
                result[str(delivery["delivery_id"])] = vendor_id
        return result

    def _resolve_source(self, source_ref: str) -> tuple[bool, str]:
        if ":" not in source_ref:
            return False, "expected a file:line reference"
        relative, line_text = source_ref.rsplit(":", 1)
        try:
            line_number = int(line_text)
        except ValueError:
            return False, "line number is not an integer"
        if line_number < 1:
            return False, "line numbers start at 1"
        root = self.data_dir.resolve()
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            return False, "source path escapes the data directory"
        if not path.is_file():
            return False, "source file does not exist"
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            return False, f"source could not be read: {exc}"
        if line_number > len(lines):
            return False, f"line {line_number} does not exist in {relative}"

        if path.suffix.lower() == ".csv":
            with path.open("r", newline="", encoding="utf-8-sig") as stream:
                reader = csv.DictReader(stream)
                if line_number == 1:
                    return True, " ".join(reader.fieldnames or [])
                for current_line, row in enumerate(reader, start=2):
                    if current_line == line_number:
                        return True, " ".join(str(value) for value in row.values() if value is not None)
            return False, f"line {line_number} is not a data row in {relative}"
        if path.suffix.lower() == ".json":
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                return False, f"JSON source is invalid: {exc}"
            return True, json.dumps(value, ensure_ascii=False, sort_keys=True)
        return True, lines[line_number - 1]

    @staticmethod
    def _normalize_number(value: str) -> str:
        try:
            number = Decimal(value.replace(",", ""))
            if number == number.to_integral_value():
                return str(int(number))
            return format(number.normalize(), "f")
        except InvalidOperation:
            return value

    @classmethod
    def _numbers(cls, text: str) -> set[str]:
        without_dates = cls._iso_date_pattern.sub(" ", text)
        without_ids = cls._identifier_pattern.sub(" ", without_dates)
        return {cls._normalize_number(token) for token in cls._number_pattern.findall(without_ids)}

    def _check_draft(self, draft: DraftToVerify) -> VerificationReport:
        text = f"{draft.subject}\n{draft.body}"
        cited_texts: list[str] = []
        invalid_refs: list[str] = []
        for source_ref in draft.source_refs:
            exists, source_text = self._resolve_source(source_ref)
            if exists:
                cited_texts.append(source_text)
            else:
                invalid_refs.append(f"{source_ref} ({source_text})")

        mentioned_ids = set(self._identifier_pattern.findall(text))
        all_record_ids = set(draft.record_ids) | mentioned_ids
        missing_ids = sorted(record_id for record_id in all_record_ids if record_id not in self._known_ids)
        unsupported_ids = sorted(
            record_id for record_id in all_record_ids
            if record_id in self._known_ids
            and not any(record_id in source_text for source_text in cited_texts)
        )
        id_reasons = []
        if missing_ids:
            id_reasons.append("unknown record id(s): " + ", ".join(missing_ids))
        if unsupported_ids:
            id_reasons.append("record id(s) are not present in cited sources: " + ", ".join(unsupported_ids))
        checks = [
            VerificationCheck(
                name="record_ids_exist",
                status="fail" if id_reasons else "pass",
                reason="; ".join(id_reasons) if id_reasons else "Every record id exists and appears in a cited source.",
            ),
            VerificationCheck(
                name="source_references_exist",
                status="fail" if invalid_refs or not draft.source_refs else "pass",
                reason=(
                    "; ".join(invalid_refs) if invalid_refs
                    else "At least one source reference is required." if not draft.source_refs
                    else "Every source reference resolves to a real data file and line."
                ),
            ),
        ]

        vendors_by_id = {str(row["vendor_id"]): row for row in self.data["vendors"]}
        relevant_vendor_ids = {
            self._record_vendor[record_id]
            for record_id in all_record_ids
            if record_id in self._record_vendor
        }
        recipient_addresses = {
            address.casefold()
            for _, address in getaddresses([draft.recipient])
            if address
        }
        matching_vendor_ids = {
            vendor_id
            for vendor_id, vendor in vendors_by_id.items()
            if recipient_addresses.intersection({
                str(vendor.get("email", "")).casefold(),
                str(vendor.get("alternate_email", "")).casefold(),
            } - {""})
        }
        recipient_ok = bool(relevant_vendor_ids) and len(matching_vendor_ids) == 1 and relevant_vendor_ids == matching_vendor_ids
        checks.append(VerificationCheck(
            name="recipient_matches_vendor",
            status="pass" if recipient_ok else "fail",
            reason=(
                "Recipient matches the vendor contact for the referenced records."
                if recipient_ok else
                f"Recipient must match the primary or alternate address for the referenced vendor(s); "
                f"expected vendor ids {sorted(relevant_vendor_ids)}, matched {sorted(matching_vendor_ids)}."
            ),
        ))

        cited_source_text = "\n".join(cited_texts)
        draft_dates = self._iso_date_pattern.findall(text)
        ambiguous_dates = self._ambiguous_date_pattern.findall(text)
        named_dates = self._named_date_pattern.findall(text)
        relative_dates = self._relative_date_pattern.findall(text)
        source_dates = set(self._iso_date_pattern.findall(cited_source_text))
        invalid_dates = []
        for claimed_date in draft_dates:
            try:
                date.fromisoformat(claimed_date)
            except ValueError:
                invalid_dates.append(f"{claimed_date} is not a valid ISO date")
            else:
                if claimed_date not in source_dates:
                    invalid_dates.append(f"{claimed_date} is not present in cited sources")
        invalid_dates.extend(f"{value} is ambiguous; use an ISO date supported by a source" for value in ambiguous_dates)
        invalid_dates.extend(f"{value} is not ISO-formatted; use an ISO date supported by a source" for value in named_dates)
        invalid_dates.extend(f"{value} is relative or ambiguous; use an ISO date supported by a source" for value in relative_dates)
        checks.append(VerificationCheck(
            name="dates_match_sources",
            status="fail" if invalid_dates else "pass",
            reason="; ".join(invalid_dates) if invalid_dates else "Every date in the draft is ISO-formatted and appears in a cited source.",
        ))

        source_numbers = self._numbers(cited_source_text)
        draft_numbers = self._numbers(text)
        unsupported_numbers = sorted(draft_numbers - source_numbers)
        checks.append(VerificationCheck(
            name="numbers_match_sources",
            status="fail" if unsupported_numbers else "pass",
            reason=(
                "Number(s) not found in cited sources: " + ", ".join(unsupported_numbers)
                if unsupported_numbers else "Every numeric figure in the draft appears in a cited source."
            ),
        ))

        promise_types = []
        if any(pattern.search(text) for pattern in self._price_promise_patterns):
            promise_types.append("price")
        if self._scope_promise_pattern.search(text):
            promise_types.append("scope")
        if self._acceptance_promise_pattern.search(text):
            promise_types.append("acceptance")
        checks.append(VerificationCheck(
            name="no_price_scope_or_acceptance_promise",
            status="fail" if promise_types else "pass",
            reason=(
                "Draft contains a promise or monetary commitment about " + ", ".join(promise_types) + "."
                if promise_types else "Draft contains no detected price, scope, or acceptance promise."
            ),
        ))

        confidence_ok = draft.confidence >= self.config.confidence_threshold_high
        if confidence_ok:
            confidence_reason = (
                f"Confidence {draft.confidence:.2f} meets the high threshold "
                f"{self.config.confidence_threshold_high:.2f}."
            )
        elif draft.confidence < self.config.confidence_threshold_low:
            confidence_reason = (
                f"Confidence {draft.confidence:.2f} is below the low threshold "
                f"{self.config.confidence_threshold_low:.2f}; hand off to a person."
            )
        else:
            confidence_reason = (
                f"Confidence {draft.confidence:.2f} is below the high threshold "
                f"{self.config.confidence_threshold_high:.2f}; hand off before this irreversible draft is sent."
            )
        checks.append(VerificationCheck(
            name="confidence_threshold",
            status="pass" if confidence_ok else "fail",
            reason=confidence_reason,
        ))

        failures = [check for check in checks if check.status == "fail"]
        if not failures:
            status: Literal["pass", "fail", "needs_human"] = "pass"
        elif all(check.name == "confidence_threshold" for check in failures):
            status = "needs_human"
        else:
            status = "fail"
        return VerificationReport(status=status, checks=checks)

    def verify_draft(self, draft: DraftToVerify | Mapping[str, Any]) -> VerificationReport:
        if isinstance(draft, DraftToVerify):
            parsed = draft
        else:
            normalized = dict(draft)
            if "source_refs" not in normalized and "sources" in normalized:
                normalized["source_refs"] = normalized.pop("sources")
            source_refs = normalized.get("source_refs")
            if isinstance(source_refs, list):
                normalized["source_refs"] = [
                    source.get("ref", source.get("source_ref", "")) if isinstance(source, Mapping) else source
                    for source in source_refs
                ]
            try:
                parsed = DraftToVerify.model_validate(normalized)
            except ValidationError as exc:
                raise ValueError(f"Draft is missing required verification fields: {exc}") from exc
        return self._check_draft(parsed)
