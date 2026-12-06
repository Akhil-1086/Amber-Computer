import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from mcp import Client

from amber.engine.service import JobService
from amber.interface.cli import build_parser, main as cli_main
from amber.interface.mcp_server import create_server
from amber.store.db import Database
from amber.tools.registry import create_default_registry


ROOT = Path(__file__).resolve().parents[1]
MCP_TOOL_NAMES = {
    "start_job", "get_status", "list_approvals", "approve", "reject",
    "advance_day", "cancel_job", "get_report", "get_log",
}


def make_service():
    temporary = tempfile.TemporaryDirectory(prefix=".test-interface-", dir=ROOT)
    root = Path(temporary.name)
    data_dir = root / "data"
    shutil.copytree(ROOT / "data", data_dir)
    database = Database(root / "state.sqlite3")
    registry = create_default_registry(data_dir, root / "outbox", root / "tool_state")
    service = JobService(
        database,
        registry,
        data_dir=data_dir,
        summary_adapter=lambda *_: {"summary": "The demo job was processed."},
    )
    return temporary, service


def test_mcp_client_lists_tools_starts_demo_job_and_gets_report():
    try:
        probe = subprocess.run(
            [sys.executable, "-c", "import asyncio; asyncio.run(asyncio.sleep(0))"],
            capture_output=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        pytest.skip("Python's asyncio loop is unavailable in this execution environment")
    if probe.returncode != 0:
        pytest.skip("Python's asyncio loop is unavailable in this execution environment")
    temporary, service = make_service()
    try:
        server = create_server(service)

        async def exercise_client():
            async with Client(server) as client:
                listed = await client.list_tools()
                assert {tool.name for tool in listed.tools} == MCP_TOOL_NAMES

                started_result = await client.call_tool(
                    "start_job", {"request": "Review the demo submittals"}
                )
                started = started_result.structured_content
                assert started["job_id"].startswith("job-")
                assert started["status"] == "done"

                report_result = await client.call_tool("get_report", {"job_id": started["job_id"]})
                report = report_result.structured_content
                assert report["summary"] == "The demo job was processed."
                assert len(report["rows"]) == 1
                assert report["rows"][0]["status"] == "done"
                assert "confidence: 0.00" in report["text"]

                missing_approver = await client.call_tool(
                    "approve", {"approval_id": "missing-approval"}
                )
                assert missing_approver.is_error

        asyncio.run(exercise_client())
    finally:
        service.close()
        temporary.cleanup()


def test_approve_without_approver_is_rejected_by_mcp_and_cli():
    temporary, service = make_service()
    try:
        server = create_server(service)
        approve_tool = next(tool for tool in server._tool_manager.list_tools() if tool.name == "approve")
        schema = approve_tool.parameters
        assert "approver" in schema["required"]

        parser = build_parser()
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(["approve", "approval-1"])
        assert exc.value.code == 2

        with pytest.raises(ValueError, match="approver is required"):
            service.approve("approval-does-not-matter", " ")
    finally:
        service.close()
        temporary.cleanup()


def test_cli_uses_same_start_and_report_actions(capsys):
    temporary, service = make_service()
    try:
        assert cli_main(["start_job", "Inspect the sample records"], service=service) == 0
        started = json.loads(capsys.readouterr().out)
        assert started["status"] == "done"

        assert cli_main(["get_report", started["job_id"]], service=service) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["summary"] == "The demo job was processed."
        assert report["rows"][0]["status"] == "done"
    finally:
        service.close()
        temporary.cleanup()
