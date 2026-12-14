import asyncio
import json
import urllib.request
import aiohttp

TRACE_ID = "trace_e2e_9901"
EDGE_TOKEN = "dev_secret_edge_token_2026"
ADMIN_API_KEY = "azark-dev-admin-key-2026"

WS_URL = f"ws://127.0.0.1:8000/ws/stream/{TRACE_ID}?token={EDGE_TOKEN}"
HTTP_URL = "http://127.0.0.1:8000/api/v1/instruct"

async def listen_websocket():
    print(f"[1] Connecting to WebSocket: {WS_URL} ...")
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(WS_URL) as ws:
            print("[+] WebSocket Handshake verified. Listening for system events...\n")
            
            # Start background task to trigger instruct API once socket is ready
            asyncio.create_task(trigger_instruct_request())

            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        event = json.loads(msg.data)
                        event_type = event.get("type", "unknown")
                        source = event.get("source", "nexus")
                        data = event.get("data", {})
                        print(f"--> [STREAM EVENT] source={source} | type={event_type} | payload={data}")
                    except json.JSONDecodeError:
                        print(f"--> [RAW] {msg.data}")
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    print("[-] WebSocket closed.")
                    break

async def trigger_instruct_request():
    await asyncio.sleep(1.0) # Wait for WebSocket listener to stabilize
    print(f"\n[2] Triggering POST /api/v1/instruct with trace_id={TRACE_ID} ...")
    
    payload = json.dumps({
        "instruction": "Output three advantages of event-driven architectures.",
        "trace_id": TRACE_ID
    }).encode("utf-8")
    
    headers = {
        "Content-Type": "application/json",
        "X-AZARK-API-KEY": ADMIN_API_KEY
    }
    
    req = urllib.request.Request(HTTP_URL, data=payload, headers=headers)
    try:
        loop = asyncio.get_running_loop()
        resp = await loop.run_in_executor(None, lambda: urllib.request.urlopen(req))
        res_data = json.loads(resp.read().decode("utf-8"))
        print("\n[+] HTTP Instruct completed successfully. Status:", res_data.get("status"))
    except Exception as e:
        print("[-] HTTP request error:", e)

if __name__ == "__main__":
    asyncio.run(listen_websocket())
