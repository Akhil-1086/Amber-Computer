"""Regenerate the deterministic, entirely fictional demo data set."""

from __future__ import annotations

import csv
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

VENDORS = [
    ("VEN-001", "Copper Finch Systems", "Mira Sol", "mira@copperfinch.example.com", "Niko Vale", "niko@copperfinch.example.com"),
    ("VEN-002", "Juniper Gridworks", "Tavi Reed", "tavi@junipergrid.example.com", "Lena Moss", "lena@junipergrid.example.com"),
    ("VEN-003", "Blue Heron Controls", "Ari North", "ari@blueheron.example.com", "Uma Lake", "uma@blueheron.example.com"),
    ("VEN-004", "Mosaic Peak Electric", "Sana Bell", "sana@mosaicpeak.example.com", "Eli Stone", "eli@mosaicpeak.example.com"),
    ("VEN-005", "Cedar Orbit Fabrication", "Ivo Gray", "ivo@cedarorbit.example.com", "Rhea Dawn", "rhea@cedarorbit.example.com"),
    ("VEN-006", "Silver Kite Mechanical", "Noa Vale", "noa@silverkite.example.com", "Bea Finch", "bea@silverkite.example.com"),
]


def write_csv(name: str, headers: list[str], rows: list[list[object]]) -> None:
    with (DATA / name).open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)


def make_submittals() -> list[list[object]]:
    late_dates = ["2026-11-10", "2026-11-12", "2026-11-14", "2026-11-17", "2026-11-19", "2026-11-21", "2026-11-24", "2026-11-27"]
    rows = []
    for n in range(1, 31):
        vendor_id = f"VEN-{((n - 1) % 6) + 1:03d}"
        if n <= 8:
            status, holder, due_date = "not_submitted", "vendor", late_dates[n - 1]
        else:
            status = ["submitted", "under_review", "approved", "revise_resubmit", "not_submitted"][n % 5]
            holder = "reviewer" if status in {"submitted", "under_review"} else "vendor"
            due_date = f"2026-12-{8 + (n % 19):02d}"
        rows.append([
            f"SUB-{n:03d}", f"26 {10 + n:02d} 00", f"Synthetic package {n:02d}",
            vendor_id, status, holder, due_date, f"{1 + (n % 3)}",
        ])
    return rows


def make_schedule() -> list[list[object]]:
    rows = []
    for n in range(1, 31):
        day = 10 + ((n * 3) % 18)
        month = 1 + ((n - 1) // 15)
        year = 2027
        rows.append([
            f"ACT-{100 + n}", f"SUB-{n:03d}", f"{year}-{month:02d}-{day:02d}",
            20 + (n % 16), 8 + (n % 8), 5 + (n % 5),
        ])
    return rows


def make_mailbox() -> None:
    mailbox = DATA / "mailbox"
    mailbox.mkdir(parents=True, exist_ok=True)
    for old in mailbox.glob("*.json"):
        old.unlink()
    scenarios = [
        ("VEN-001", "SUB-001", "promise", "We expect to send SUB-001 on 2026-12-11."),
        ("VEN-002", "SUB-002", "out_of_office", "I am out of office until 2026-12-09. Please contact our team inbox for urgent matters."),
        ("VEN-003", "SUB-003", "bounce", "Delivery Status Notification: message to ari@blueheron.example.com could not be delivered."),
        ("UNKNOWN", "SUB-004", "unknown_sender", "I can send the drawing set tomorrow. Please update SUB-004."),
        ("VEN-005", "SUB-005", "missing_attachment", "Attached is the revised SUB-005 datasheet for review.",),
        ("VEN-006", "SUB-006", "delay", "SUB-006 is delayed while our shop checks the dimensions. We will send an update next week."),
        ("VEN-001", "SUB-007", "submitted", "The SUB-007 package was uploaded today as revision 2."),
        ("VEN-002", "SUB-008", "question", "Could you confirm whether SUB-008 needs the alternate finish schedule?"),
        ("VEN-003", "SUB-009", "reviewer_note", "We forwarded SUB-009 to the design reviewer on 2026-12-02."),
        ("VEN-004", "SUB-010", "promise", "We plan to return SUB-010 with corrections on 2026-12-15."),
        ("VEN-005", "SUB-011", "out_of_office", "I will be away through 2026-12-12; responses may be delayed."),
        ("VEN-006", "SUB-012", "dispute", "Our records show SUB-012 was sent on 2026-11-26. Please check your log."),
        ("VEN-001", "SUB-013", "unrelated", "Thanks for the coordination call. We will review the open list."),
        ("VEN-002", "SUB-014", "promise", "SUB-014 is planned to ship on 2026-12-18."),
        ("VEN-003", "SUB-015", "attachment", "Please see the attached compliance sheet for SUB-015."),
        ("VEN-004", "SUB-016", "delay", "SUB-016 needs one more internal check; we cannot confirm a date yet."),
        ("VEN-005", "SUB-017", "submitted", "Revision 3 for SUB-017 is ready for your review."),
        ("VEN-006", "SUB-018", "schedule_change", "The site sequence moved: required-on-site for ACT-118 is now 2027-03-05."),
        ("VEN-001", "SUB-019", "question", "Who should receive the SUB-019 sample board?"),
        ("VEN-002", "SUB-020", "promise", "We expect SUB-020 to be ready by 2026-12-22."),
    ]
    vendor_map = {v[0]: v for v in VENDORS}
    for i, scenario in enumerate(scenarios, start=1):
        vendor_id, submittal_id, kind, body = scenario
        vendor = vendor_map.get(vendor_id)
        sender = vendor[3] if vendor else "mystery@unlisted.example.net"
        if kind == "bounce":
            sender = "mailer-daemon@example.com"
        item = {
            "id": f"MAIL-{i:03d}",
            "thread": f"THREAD-{submittal_id}",
            "sender": sender,
            "date": f"2026-12-{(i + 4):02d}T09:00:00+05:30",
            "subject": f"{submittal_id} {kind.replace('_', ' ')} update",
            "body": body,
            "attachments": ["SUB-015_compliance.pdf"] if kind == "attachment" else [],
            "scenario": kind,
        }
        if kind == "missing_attachment":
            item["body"] += " The file name mentioned here is SUB-005_datasheet.pdf."
        (mailbox / f"{item['id']}.json").write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    DATA.mkdir(exist_ok=True)
    write_csv("vendors.csv", ["vendor_id", "name", "contact", "email", "alternate_contact", "alternate_email"], VENDORS)
    write_csv("submittals.csv", ["submittal_id", "spec_section", "item", "vendor_id", "status", "holder", "due_date", "revision"], make_submittals())
    write_csv("schedule.csv", ["activity_id", "submittal_id", "required_on_site_date", "lead_time_days", "review_days", "resubmittal_buffer_days"], make_schedule())
    write_csv("purchase_orders.csv", ["po_id", "vendor_id", "package", "status", "order_date", "required_on_site_date", "amount_usd"], [
        [f"PO-{n:03d}", f"VEN-{((n - 1) % 6) + 1:03d}", name, status, date, required, amount]
        for n, name, status, date, required, amount in [
            (1, "Switchgear package", "open", "2026-10-20", "2027-03-15", "48200.00"),
            (2, "Air handling units", "open", "2026-11-02", "2027-02-28", "36750.00"),
            (3, "Pump package", "partially_received", "2026-10-14", "2027-01-30", "12900.00"),
            (4, "Cable tray package", "open", "2026-11-18", "2027-03-22", "8450.00"),
            (5, "Valve package", "closed", "2026-09-25", "2026-12-20", "5200.00"),
        ]
    ])
    write_csv("deliveries.csv", ["delivery_id", "po_id", "expected_date", "delivered_date", "quantity_ordered", "quantity_received", "status"], [
        ["DEL-001", "PO-001", "2027-02-20", "", 12, 0, "not_shipped"],
        ["DEL-002", "PO-002", "2027-02-10", "", 4, 0, "not_shipped"],
        ["DEL-003", "PO-003", "2026-11-30", "2026-12-02", 6, 4, "short_delivery"],
        ["DEL-004", "PO-004", "2027-03-01", "", 80, 0, "not_shipped"],
        ["DEL-005", "PO-005", "2026-12-01", "2026-12-01", 20, 20, "complete"],
        ["DEL-006", "PO-003", "2026-12-08", "", 2, 0, "awaiting_balance"],
    ])
    make_mailbox()


if __name__ == "__main__":
    main()
