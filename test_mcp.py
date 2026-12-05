
import asyncio
from fastmcp import Client


async def main():

    # Connect to our MCP server
    async with Client("server.py") as client:

        print("\nConnected to MCP Server!")

        # Discover available tools
        tools = await client.list_tools()

        print("\nAvailable Tools:")

        for tool in tools:
            print("-", tool.name)

        # Request execution of get_pods
        print("\nRequesting pod information...")

        result = await client.call_tool(
            "get_pods",
            {"namespace": "sre-lab"}
        )

        print("\nKubernetes Response:")
        print(result)


asyncio.run(main())

