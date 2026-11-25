import asyncio
import json
import sys
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_client import NLIPClient


async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "normal"
    client = NLIPClient({"coordinator": "http://127.0.0.1:8010/nlip"}, identity="user")
    message = NLIPMessage.text("Research how the integration of AI tools in the workplace impacts employee job satisfaction")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": mode},
    ))
    response = await client.send("coordinator", message)
    print(json.dumps(response.content, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
