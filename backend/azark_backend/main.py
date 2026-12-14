import os
import sys
from pathlib import Path
_ROOT = str(Path(__file__).resolve().parent if "gateway" not in str(Path(__file__)) else Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# main.py
import uvicorn

if __name__ == "__main__":
    """
    Main entry point.
    Starts the Uvicorn ASGI server which handles the FastAPI application
    and implicitly manages the AZARK OS kernel lifecycle.
    """
    bind_host = os.getenv("AZARK_BIND_HOST", "127.0.0.1").strip() or "127.0.0.1"
    bind_port = int(os.getenv("AZARK_BIND_PORT", "8000"))
    uvicorn.run("api.server:app", host=bind_host, port=bind_port, reload=True)
