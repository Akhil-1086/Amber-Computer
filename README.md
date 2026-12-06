# Amber Computer

Amber is a small construction-work agent for the Track 01 challenge. It reads
project records, plans work, tracks jobs over a simulated clock, checks claims
against cited sources, and protects irreversible actions with approval and
duplicate-send controls. It includes submittal follow-up and a delivery
follow-up plan for short or late deliveries. Email is written to a local mock
outbox; the project does not connect to a real mail service.

## Requirements and setup

- Python 3.11 or newer
- `pip`

From the repository root, install the pinned dependencies with one command:

```sh
python -m pip install -r requirements.txt
```

The dependency versions, including the official MCP Python SDK, are pinned in
`requirements.txt`. To run the test suite:

```sh
python -m pytest
```

## Run the demo

Run the seven-day synthetic event simulation:

```sh
python -m amber.sim.run
```

The simulator applies the events in `amber/sim/events.yaml` and prints a JSON
summary. It uses a persisted simulated date in `data/simulation.sqlite3`, so a
later run continues from the last saved date. A standalone simulation can show
`"actions": []`; it applies events but does not start a follow-up job. For a
fresh baseline date, set `AMBER_DB_PATH` to a new SQLite filename before
running it.

PowerShell example:

```powershell
$env:AMBER_DB_PATH = ".\data\simulation-fresh.sqlite3"
python -m amber.sim.run
Remove-Item Env:AMBER_DB_PATH
```

To run the delivery follow-up workflow, use PowerShell from the repository
root. These commands keep the returned IDs in variables, so you do not need to
type placeholders such as `JOB_ID` or `APPROVAL_ID`:

```powershell
$job = python -m amber.interface.cli start_job "Follow up on short or late deliveries" | ConvertFrom-Json
$job | Format-List job_id,status

$pending = python -m amber.interface.cli list_approvals $job.job_id | ConvertFrom-Json
$pending.approvals | Format-List id,status,idem_key,reason
```

The delivery job should be `waiting` with a pending approval. No message is
written while it waits. Approve the exact pending action:

```powershell
$approvalId = $pending.approvals[0].id
$approverName = Read-Host "Approver name"
python -m amber.interface.cli approve $approvalId --approver $approverName --reason "Reviewed the cited delivery facts"
python -m amber.interface.cli get_status $job.job_id
Get-ChildItem .\data\outbox\*.eml
```

After approval, the job should be `done`, and one mock email should be present
in the local outbox. The email is not sent to a real supplier. If approval was
already recorded, the CLI may return `"changed": false`; this means the repeat
click did not change the existing decision.

To approve the delivery email, run:
```powershell
$jobId = "job-379e56c02dfc4b90a03eddb872cdab47"
$pending = python -m amber.interface.cli list_approvals $jobId | ConvertFrom-Json
$pending.approvals | Format-List id,status,idem_key

$approvalId = $pending.approvals[0].id
$approverName = Read-Host "Approver name"
python -m amber.interface.cli approve $approvalId --approver $approverName --reason "Reviewed the cited delivery facts"
python -m amber.interface.cli get_status $jobId
```
For a fresh simulator run starting at 2026-12-05, use a new database filename:

```powershell
$env:AMBER_DB_PATH = ".\data\simulation-clean.sqlite3"
python -m amber.sim.run
Remove-Item Env:AMBER_DB_PATH
```

The general submittal planner is currently a fixed stub. Starting a submittal
request does not yet demonstrate a complete late-submittal chase.

The CLI also supports `list_approvals`, `approve`, `reject`, `advance_day`, and
`cancel_job`. Approval commands require an approver name.

## Run the scorecard

The scorecard runs 200 seeded, code-only scenarios by default. It checks
duplicates, approval enforcement, source verification, late-item detection,
and crash recovery against `data/scorecard_expected.json`.

```sh
python -m amber.sim.scorecard --seeds 200
```

Measured on the development machine on 2026-12-06:

| Measure | Result |
|---|---:|
| Seeds | 200 |
| Duplicate sends | 0 |
| Unapproved irreversible actions | 0 |
| Unsourced claims accepted | 0 |
| Late submittals found | 1,600 (8 per run) |
| Crash recoveries | 200/200 |
| Model calls / cost per run | 0 / $0.000000 |
| Scorecard runtime per run | about 0.05 s |

This timing is for the whole code-only scenario per seed, not a live model
response. The scorecard deliberately makes no model or network calls, so its
model cost is zero. Runtime varies by machine.

## Connect over MCP

The server uses the official MCP Python SDK and stdio transport. Configure an
MCP client to start it from the repository root with:

```sh
python -m amber.interface.mcp_server
```

For clients using a JSON server configuration, add an entry like this and
replace the example repository path with its absolute path. Use the Python
executable that has this repository's requirements installed.

```json
{
  "mcpServers": {
    "amber": {
      "command": "python",
      "args": ["-m", "amber.interface.mcp_server"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\amber-repo",
        "AMBER_MCP_TRANSPORT": "stdio"
      }
    }
  }
}
```

The MCP server exposes `start_job`, `get_status`, `list_approvals`, `approve`,
`reject`, `advance_day`, `cancel_job`, `get_report`, and `get_log`. State is
stored in SQLite under `data/` by default. Set `AMBER_DB_PATH` and
`AMBER_DATA_DIR` to use another database and data directory.

## Data origin

All project records and email messages are synthetic. They describe fictional
projects, vendors, people, purchase orders, deliveries, schedule dates, and
correspondence. Vendor email addresses use reserved example domains. The
fixtures were generated deterministically by
`scripts/generate_synthetic_data.py`; the generator and details are described
in `data/README.md`. No real vendor or project data is included.

## Models, cost, and response time

`config.yaml` names Anthropic Claude Sonnet 5.5 (`claude-sonnet-5-5`) as the
default model. The reply reader and report-summary paragraph use the model
adapter. Live model calls use `ANTHROPIC_API_KEY`; set
`AMBER_MODEL_MODE` to `live`, `record`, or `replay`. Record mode stores replies
by request hash, while replay mode does not access the network. Model name,
tokens, elapsed seconds, and estimated cost are logged for model completions.

The scorecard uses no model, as reported above. Live response time and cost
depend on the prompt, provider, network, and model response; there is no live
model timing or per-run cost claimed by the code-only scorecard. The adapter's
default estimate uses $2 per million input tokens and $10 per million output
tokens for `claude-sonnet-5-5`; set `AMBER_MODEL_INPUT_PRICE_PER_MTOK` and
`AMBER_MODEL_OUTPUT_PRICE_PER_MTOK` to override the estimate.

## Known limits

- The planner currently uses a fixed stub plan. Model-backed specialists use
  the model adapter, but planning is not yet driven by a live model. The
  delivery workflow uses its checked-in plan template; general planning uses a
  fixed stub for a predictable offline demo. This is a deliberate reliability
  choice, not a model-driven planner.
- The reply reader and report-summary paragraph use the model adapter.
  Schedule-risk calculations and email drafting are deterministic Python code,
  not model-driven.
- The simulator, mailbox, purchase orders, deliveries, and vendors are local
  fixtures. Mock email never reaches a supplier.
- The delivery workflow is template-based and currently handles the fields and
  follow-up rules in the synthetic sample data.
- Live model calls need a valid API key and network access. Replay requires a
  matching recorded reply; without one it returns `needs_human`.
- Scorecard cost and response time describe code-only scenarios, not live
  model or external service performance.
