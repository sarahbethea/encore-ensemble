"""
Server check for the final project (Liner Notes): start the Wikipedia MCP server over stdio,
then run the three MCP phases and print what happened.

    python mcp_client/server_check.py

  1. initialize  -> the negotiated protocol version and the server's name and version
  2. tools/list  -> every tool the server offers (Encore will allowlist only a few)
  3. tools/call  -> one real call: get_summary for an artist

Read-only: it makes one Wikipedia request and changes nothing.
"""

import asyncio
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# The server runs in its own virtual environment (mcp_servers/wikipedia/.venv), with exact versions
# from mcp_servers/wikipedia/requirements.lock. Its packages conflict with Chroma's, so it can't
# share Encore's environment, and it doesn't need to because it is a separate process.
SERVER_DIR = Path(__file__).resolve().parent.parent / "mcp_servers" / "wikipedia"
SERVER_PYTHON = SERVER_DIR / ".venv" / "bin" / "python"

# cwd is a temp folder, not encore/, so the server's load_dotenv() can never read Encore's .env.
# No env is passed, so the SDK gives the server only a minimal environment (no Encore secrets).
# launch.py runs the unmodified server with Encore's own User-Agent (see that file for why).
SERVER = StdioServerParameters(
    command=str(SERVER_PYTHON),
    args=[str(SERVER_DIR / "launch.py"), "--user-agent", "Encore-CSCI391/0.1 (student project)",
          "--transport", "stdio", "--log-level", "WARNING"],
    cwd=tempfile.gettempdir(),
)

CHECK_TOOL = "get_summary"
CHECK_ARGUMENTS = {"title": "Khruangbin"}


async def main() -> None:
    async with stdio_client(SERVER) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            # Phase 1: initialize
            init = await session.initialize()
            print("== initialize")
            print(f"protocol version: {init.protocolVersion}")
            print(f"server:           {init.serverInfo.name} {init.serverInfo.version}")

            # Phase 2: tools/list
            listing = await session.list_tools()
            print(f"\n== tools/list ({len(listing.tools)} tools)")
            for tool in listing.tools:
                first_line = (tool.description or "").strip().splitlines()[0] if tool.description else ""
                print(f"- {tool.name}: {first_line}")

            # Phase 3: tools/call
            print(f"\n== tools/call {CHECK_TOOL} {CHECK_ARGUMENTS}")
            result = await session.call_tool(CHECK_TOOL, CHECK_ARGUMENTS)
            print(f"isError: {result.isError}")
            for block in result.content:
                if block.type == "text":
                    print(block.text[:1200])
                else:
                    print(f"({block.type} content)")


if __name__ == "__main__":
    asyncio.run(main())
