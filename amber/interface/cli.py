"""Command-line frontend for the same engine operations as the MCP server."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from amber.engine.service import JobService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="amber", description="Run Amber construction jobs.")
    actions = parser.add_subparsers(dest="action", required=True)

    start = actions.add_parser("start_job", help="start a construction job")
    start.add_argument("request")

    status = actions.add_parser("get_status", help="get saved job status")
    status.add_argument("job_id")

    approvals = actions.add_parser("list_approvals", help="list job approvals")
    approvals.add_argument("job_id")

    approve = actions.add_parser("approve", help="approve a saved action")
    approve.add_argument("approval_id")
    approve.add_argument("--approver", required=True)
    approve.add_argument("--reason", default="")

    reject = actions.add_parser("reject", help="reject a saved action")
    reject.add_argument("approval_id")
    reject.add_argument("--approver", required=True)
    reject.add_argument("--reason", required=True)

    advance = actions.add_parser("advance_day", help="advance the simulated clock")
    advance.add_argument("job_id")
    advance.add_argument("--days", type=int, default=1)

    cancel = actions.add_parser("cancel_job", help="cancel a job")
    cancel.add_argument("job_id")

    report = actions.add_parser("get_report", help="build a sourced job report")
    report.add_argument("job_id")

    log = actions.add_parser("get_log", help="show the append-only job log")
    log.add_argument("job_id")
    return parser


def dispatch(service: JobService, action: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Delegate one CLI action to its engine service method."""
    if action == "start_job":
        return service.start_job(arguments["request"])
    if action == "get_status":
        return service.get_status(arguments["job_id"])
    if action == "list_approvals":
        return service.list_approvals(arguments["job_id"])
    if action == "approve":
        return service.approve(arguments["approval_id"], arguments["approver"], arguments["reason"])
    if action == "reject":
        return service.reject(arguments["approval_id"], arguments["approver"], arguments["reason"])
    if action == "advance_day":
        return service.advance_day(arguments["job_id"], arguments["days"])
    if action == "cancel_job":
        return service.cancel_job(arguments["job_id"])
    if action == "get_report":
        return service.get_report(arguments["job_id"])
    if action == "get_log":
        return service.get_log(arguments["job_id"])
    raise ValueError(f"Unknown action: {action}")


def main(argv: Sequence[str] | None = None, service: JobService | None = None) -> int:
    args = build_parser().parse_args(argv)
    engine = service or JobService.from_environment()
    try:
        result = dispatch(engine, args.action, vars(args))
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception as exc:
        print(f"amber: {exc}", file=sys.stderr)
        return 2
    finally:
        if service is None:
            engine.close()


if __name__ == "__main__":
    raise SystemExit(main())
