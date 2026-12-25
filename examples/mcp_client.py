"""Run after installing the SDK and the optional official mcp client."""
import asyncio
import json
import sys

from mcp import Client, StdioServerParameters


async def demo():
    flags = ["-I"] if sys.flags.isolated else []
    command = StdioServerParameters(command=sys.executable, args=[*flags, "-m", "pulso_sdk", "mcp"])
    async with Client(command, read_timeout_seconds=5) as client:
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {"pulso_observe", "pulso_propose"}
        response = await client.call_tool("pulso_observe", {})
        geometry = json.loads(response.content[0].text)
        args = {"view": geometry["view"], "action": {"op": "click", "x_norm": 250, "y_norm": 400}}
        staged = await client.call_tool("pulso_propose", args)
        result = json.loads(staged.content[0].text)
        assert result == {"status": "preview_only", "point": [400, 240]}
        replay = await client.call_tool("pulso_propose", args)
        assert replay.is_error
        print(client.protocol_version, result, "Replay rejected")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(demo(), timeout=20))
