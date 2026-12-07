
import asyncio
from fastmcp import Client


async def main():

    async with Client("server.py") as client:

        print("Connected to KubeSRE MCP Server")

        result = await client.call_tool(
            "get_pods",
            {"namespace": "sre-lab"}
        )

        print("\nPOD STATUS:")
        print(result)

        # Get the actual pod name
        pods = await client.call_tool(
            "get_pods",
            {"namespace": "sre-lab"}
        )

        # FastMCP results are returned as tool results.
        # Extract the pod name from structured content.
        data = pods.structured_content

        if not data and pods.content:
            import json
            data = json.loads(pods.content[0].text)

        for pod in data or []:

            print("\nINVESTIGATING:", pod["name"])

            details = await client.call_tool(
                "describe_pod",
                {
                    "pod_name": pod["name"],
                    "namespace": "sre-lab"
                }
            )

            events = await client.call_tool(
                "get_pod_events",
                {
                    "pod_name": pod["name"],
                    "namespace": "sre-lab"
                }
            )

            print("DESCRIPTION:", details)
            print("EVENTS:", events)


asyncio.run(main())
