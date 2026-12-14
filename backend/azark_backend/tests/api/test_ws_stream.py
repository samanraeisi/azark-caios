import asyncio
import json
import pathlib
import re
import sys
import aiohttp

API_KEY = "azark-dev-admin-key-2026"
BASE_URL = "http://127.0.0.1:8000"
WS_URL = "ws://127.0.0.1:8000/ws/stream"

def discover_ws_contract():
    """Inspect api files to identify exact parameters and message schema."""
    api_dir = pathlib.Path("api")
    tests_dir = pathlib.Path("tests/api")
    contract_info = {"headers": {"X-AZARK-API-KEY": API_KEY}, "params": {}}

    for file_path in list(api_dir.rglob("*.py")) + list(tests_dir.rglob("*.py")):
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        if "/ws/stream" in content:
            # Check if query parameter auth is explicitly used
            if "query_params" in content or "api_key: str = Query" in content:
                contract_info["params"]["api_key"] = API_KEY
                contract_info["params"]["token"] = API_KEY
    return contract_info

async def stream_tokens():
    contract = discover_ws_contract()
    headers = contract["headers"]
    params = contract["params"]

    # Construct the instruction payload
    test_payload = {
        "instruction": "Explain the concept of an event-driven architecture in three concise bullet points.",
        "stream": True
    }

    print(f"[+] Connecting to {WS_URL} ...")
    async with aiohttp.ClientSession() as session:
        try:
            async with session.ws_connect(
                WS_URL,
                headers=headers,
                params=params,
                timeout=30.0
            ) as ws:
                print(f"[+] WebSocket connection established. Sending payload: {test_payload['instruction']}\n")
                await ws.send_json(test_payload)

                print("--- LIVE TOKEN STREAM START ---")
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            data = json.loads(msg.data)
                            # Handle standard event streaming conventions
                            if isinstance(data, dict):
                                token = data.get("token") or data.get("content") or data.get("delta") or data.get("text")
                                if token:
                                    sys.stdout.write(token)
                                    sys.stdout.flush()
                                elif data.get("status") in ["COMPLETED", "completed", "done", "finished"]:
                                    print(f"\n\n[+] Stream status: {data.get('status')}")
                                    break
                                else:
                                    print(f"\n[EVENT] {data}")
                            else:
                                sys.stdout.write(str(data))
                                sys.stdout.flush()
                        except json.JSONDecodeError:
                            sys.stdout.write(msg.data)
                            sys.stdout.flush()

                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        print(f"\n[-] WebSocket closed: {msg.data}")
                        break

                print("\n--- LIVE TOKEN STREAM END ---")

        except aiohttp.ClientConnectorError as e:
            print(f"[-] Connection failed (ensure uvicorn is running on port 8000): {e}")
        except Exception as e:
            print(f"[-] Streaming error encountered: {type(e).__name__}: {e}")

if __name__ == "__main__":
    asyncio.run(stream_tokens())
