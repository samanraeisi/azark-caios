from __future__ import annotations

import logging
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, Query, Request

from core.knowledge.kiwix_client import (
    KiwixClient,
    KiwixHealth,
    KiwixSearchResult,
    create_kiwix_client,
)
from core.security.api_auth import Role, require_role

logger = logging.getLogger("AZARK.API.Kiwix")

router = APIRouter(prefix="/api/v1/knowledge/kiwix", tags=["Kiwix Offline Knowledge"])


def _get_kiwix_client(request: Request) -> KiwixClient:
    """Dependency to get or create KiwixClient from app state."""
    if not hasattr(request.app.state, "kiwix_client") or request.app.state.kiwix_client is None:
        request.app.state.kiwix_client = create_kiwix_client()
    return request.app.state.kiwix_client


@router.get(
    "/status",
    response_model=KiwixHealth,
    dependencies=[Depends(require_role(Role.READ))],
    summary="Get Kiwix health status and indexed ZIM books",
)
async def kiwix_status(request: Request) -> KiwixHealth:
    """
    Returns live Kiwix health and indexed ZIM books.
    Fail-closed: returns available=False on any connection failure.
    """
    client = _get_kiwix_client(request)
    return await client.health()


@router.get(
    "/search",
    response_model=List[KiwixSearchResult],
    dependencies=[Depends(require_role(Role.READ))],
    summary="Search Kiwix offline documentation",
)
async def kiwix_search(
    request: Request,
    q: str = Query(..., alias="q", min_length=1, max_length=500, description="Search query"),
    book: Optional[str] = Query(None, description="Optional book name to restrict search"),
    limit: int = Query(5, ge=1, le=20, description="Maximum number of results"),
    include_excerpt: bool = Query(False, description="Include cleaned plain-text excerpts for RAG grounding"),
) -> List[KiwixSearchResult]:
    """
    Searches Kiwix for the given query and returns structured grounded excerpts.
    Returns empty list on any failure (fail-closed).
    """
    client = _get_kiwix_client(request)
    return await client.search(
        query=q,
        book=book,
        limit=limit,
        include_excerpt=include_excerpt,
    )
