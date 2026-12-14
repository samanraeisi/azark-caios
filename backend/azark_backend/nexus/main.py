"""
AZARK OS — Real Nexus CLI Entrypoint.
Bootstraps the production NexusGateway and executes an instruction from CLI args
or AZARK_CLI_INSTRUCTION without any mock event bus, intent, or context stubs.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any, Optional

from nexus.application.gateway import NexusGateway

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s - %(name)s - %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("AZARK.Nexus.CLI")


async def run_nexus(
    instruction: Optional[str] = None,
    *,
    session_id: str = "nexus_cli_session",
) -> Any:
    """Initializes the real NexusGateway, submits an instruction, and shuts down cleanly."""
    resolved_instruction = (
        (instruction or "").strip()
        or " ".join(sys.argv[1:]).strip()
        or os.getenv("AZARK_CLI_INSTRUCTION", "").strip()
    )
    if not resolved_instruction:
        raise ValueError(
            "No instruction provided. Pass an instruction as CLI arguments or set AZARK_CLI_INSTRUCTION."
        )

    gateway = NexusGateway()
    init_fn = getattr(gateway, "initialize", None)
    if callable(init_fn):
        maybe_coro = init_fn()
        if asyncio.iscoroutine(maybe_coro):
            await maybe_coro

    try:
        logger.info("Submitting instruction to live NexusGateway (session=%s)", session_id)
        result = await gateway.submit(
            instruction=resolved_instruction,
            context_data={"session_id": session_id, "source": "nexus.cli"},
        )
        logger.info("NexusGateway completed instruction.")
        return result
    finally:
        shutdown_fn = getattr(gateway, "shutdown", None)
        if callable(shutdown_fn):
            maybe_coro = shutdown_fn()
            if asyncio.iscoroutine(maybe_coro):
                await maybe_coro


if __name__ == "__main__":
    output = asyncio.run(run_nexus())
    print(output)
