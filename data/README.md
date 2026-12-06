# Synthetic sample data

All records in this directory are synthetic and were created for the Amber
Computer hackathon demo. No real companies, people, contact details, projects,
or correspondence are represented. Vendor and sender addresses use reserved
`example.com`, `example.net`, or `example.org` domains.

The files were generated deterministically by `scripts/generate_synthetic_data.py`.
The dates are anchored to a fictional project snapshot on 2026-12-05. Exactly
eight vendor-held submittals have due dates more than seven calendar days before
that snapshot. Schedule dates, lead times, review periods, purchase orders, and
delivery quantities are invented test values. Mailbox JSON messages are short
fixtures written to cover common reply and failure cases, including promises,
out-of-office notices, a bounce, an unknown sender, a claimed but absent
attachment, and a schedule date change.

Regenerate the CSV and mailbox fixtures with:

```sh
python scripts/generate_synthetic_data.py
```

Validate and load the files with `amber.tools.data_loader.load_sample_data`.
