"""MCP entry point exposing the engine's job actions."""

from __future__ import annotations

import os
from typing import Any

from mcp.server import MCPServer

from amber.engine.service import JobService


def create_server(service: JobService | None = None) -> MCPServer:
    """Create the official MCP SDK server and bind each tool to one engine call."""
    engine = service or JobService.from_environment()
    server = MCPServer("Amber Computer", instructions="Construction job management backed by Amber's durable engine.")

    async def start_job(request: str) -> dict[str, Any]:
        """Start a construction job from a plain-English request."""
        return engine.start_job(request)

    async def get_status(job_id: str) -> dict[str, Any]:
        """Return the saved job status, steps, and blockers."""
        return engine.get_status(job_id)

    async def list_approvals(job_id: str) -> dict[str, Any]:
        """List approval requests and decisions for a job."""
        return engine.list_approvals(job_id)

    async def approve(approval_id: str, approver: str, reason: str = "") -> dict[str, Any]:
        """Approve one exact saved action payload; approver is required."""
        return engine.approve(approval_id, approver, reason)

    async def reject(approval_id: str, approver: str, reason: str) -> dict[str, Any]:
        """Reject one saved action payload with a reason."""
        return engine.reject(approval_id, approver, reason)

    async def advance_day(job_id: str, days: int = 1) -> dict[str, Any]:
        """Advance the simulated project clock and tick the job."""
        return engine.advance_day(job_id, days)

    async def cancel_job(job_id: str) -> dict[str, Any]:
        """Cancel a job and its open steps."""
        return engine.cancel_job(job_id)

    async def get_report(job_id: str) -> dict[str, Any]:
        """Build a sourced report from the saved state."""
        return engine.get_report(job_id)

    async def get_log(job_id: str) -> dict[str, Any]:
        """Return the append-only job log in order."""
        return engine.get_log(job_id)

    for fn in (start_job, get_status, list_approvals, approve, reject, advance_day, cancel_job, get_report, get_log):
        server.add_tool(fn, name=fn.__name__)
    return server


def main() -> None:
    service = JobService.from_environment()
    server = create_server(service)
    try:
        server.run(os.getenv("AMBER_MCP_TRANSPORT", "stdio"))
    finally:
        service.close()


if __name__ == "__main__":
    main()
