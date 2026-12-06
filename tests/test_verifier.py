from amber.engine.verifier import Verifier


def valid_draft():
    return {
        "record_ids": ["SUB-001"],
        "source_refs": ["submittals.csv:2", "vendors.csv:2"],
        "recipient": "mira@copperfinch.example.com",
        "subject": "SUB-001 submittal follow-up",
        "body": "Our log shows SUB-001 was due 2026-11-10. Please send the outstanding package.",
        "confidence": 0.9,
    }


def check(report, name):
    return next(item for item in report.checks if item.name == name)


def test_valid_draft_passes_each_check():
    report = Verifier().verify_draft(valid_draft())

    assert report.status == "pass"
    assert all(item.status == "pass" for item in report.checks)


def test_invented_record_id_fails_with_reason():
    draft = valid_draft()
    draft["record_ids"] = ["SUB-999"]
    draft["body"] += " Reference SUB-999 in your response."

    report = Verifier().verify_draft(draft)

    result = check(report, "record_ids_exist")
    assert result.status == "fail"
    assert "SUB-999" in result.reason


def test_wrong_date_fails_with_reason():
    draft = valid_draft()
    draft["body"] = "Our log shows SUB-001 was due 2026-12-31. Please send the package."

    report = Verifier().verify_draft(draft)

    result = check(report, "dates_match_sources")
    assert result.status == "fail"
    assert "2026-12-31" in result.reason


def test_non_iso_date_fails_with_reason():
    draft = valid_draft()
    draft["body"] = "Our log shows SUB-001 was due December 10, 2026."

    report = Verifier().verify_draft(draft)

    result = check(report, "dates_match_sources")
    assert result.status == "fail"
    assert "December 10, 2026" in result.reason


def test_price_promise_fails_with_reason():
    draft = valid_draft()
    draft["body"] = "We will reduce the price to $10 if you send SUB-001."

    report = Verifier().verify_draft(draft)

    result = check(report, "no_price_scope_or_acceptance_promise")
    assert result.status == "fail"
    assert "price" in result.reason


def test_missing_source_and_wrong_recipient_fail():
    draft = valid_draft()
    draft["source_refs"] = ["submittals.csv:999"]
    draft["recipient"] = "wrong@example.com"

    report = Verifier().verify_draft(draft)

    assert check(report, "source_references_exist").status == "fail"
    assert check(report, "recipient_matches_vendor").status == "fail"


def test_low_confidence_hands_off():
    draft = valid_draft()
    draft["confidence"] = 0.4

    report = Verifier().verify_draft(draft)

    assert report.status == "needs_human"
    result = check(report, "confidence_threshold")
    assert result.status == "fail"
    assert "hand off" in result.reason


def test_scope_and_acceptance_promises_fail():
    verifier = Verifier()
    scope = valid_draft()
    scope["body"] = "We will include this extra work in our scope."
    accept = valid_draft()
    accept["body"] = "We accept and approve the substitution for SUB-001."

    assert check(verifier.verify_draft(scope), "no_price_scope_or_acceptance_promise").status == "fail"
    assert check(verifier.verify_draft(accept), "no_price_scope_or_acceptance_promise").status == "fail"
