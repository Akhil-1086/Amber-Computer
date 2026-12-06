import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

VENV_PYTHON = r"C:\Users\Akhil\amber-mcp-test\.venv-mcp\Scripts\python.exe"

async def main():
    server_params = StdioServerParameters(
        command=VENV_PYTHON,
        args=["-m", "amber.interface.mcp_server"],
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("TOOLS FOUND:", [t.name for t in tools.tools])

            result = await session.call_tool(
                "start_job",
                {"request": "Chase every submittal more than a week late"},
            )
            print("START_JOB RESULT:", result)

asyncio.run(main())