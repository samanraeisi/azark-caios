import asyncio
import traceback
from nexus.application.gateway import NexusGateway

async def main():
    print("[1] Initializing Gateway...")
    gw = NexusGateway()
    print("[2] Submitting request...")
    try:
        res = await asyncio.wait_for(
            gw.submit("search the web for the current price of gold"),
            timeout=25.0
        )
        print("[3] Completed successfully:", res)
    except asyncio.TimeoutError:
        print("[!] TIMEOUT: Frozen for 25s!")
    except Exception as e:
        print(f"[!] FAILED with error: {e}")
        traceback.print_exc()

if __name__ == "__main__":
    asyncio.run(main())
