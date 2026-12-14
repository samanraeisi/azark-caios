"""
AZARK OS — Project Nomad Read-Only Gateway Router (AG10-03).
Exposes offline knowledge retrieval, catalog status, and hybrid search.
"""

import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query, HTTPException, status
from core.security.api_auth import AuthPrincipal, Role, require_role
from pydantic import BaseModel

from core.memory.nomad_client import NomadVaultClient

logger = logging.getLogger("AZARK.API.NomadRouter")

router = APIRouter(prefix="/api/v1/nomad", tags=["Project Nomad"])

_nomad_client: Optional[NomadVaultClient] = None


def get_nomad_client() -> NomadVaultClient:
    global _nomad_client
    if _nomad_client is None:
        _nomad_client = NomadVaultClient()
    return _nomad_client


class NomadStatusResponse(BaseModel):
    status: str = "ok"
    vault: Dict[str, Any]


class NomadBookItem(BaseModel):
    id: str
    title: str
    url: str


class NomadBooksResponse(BaseModel):
    status: str = "ok"
    count: int
    books: List[NomadBookItem]


class NomadSearchResponse(BaseModel):
    status: str = "ok"
    query: str
    total_matches: int
    vector_results: List[Dict[str, Any]]
    document_results: List[Dict[str, Any]]


@router.get("/status", response_model=NomadStatusResponse)
async def get_nomad_status(
    client: NomadVaultClient = Depends(get_nomad_client),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
):
    """Returns real-time health and point counts of offline Nomad services."""
    try:
        status_report = await client.get_vault_status()
        return NomadStatusResponse(status="ok", vault=status_report)
    except Exception as exc:
        logger.error(f"Failed to fetch Nomad status: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Nomad vault unavailable: {str(exc)}",
        )


@router.get("/books", response_model=NomadBooksResponse)
async def list_nomad_books(
    client: NomadVaultClient = Depends(get_nomad_client),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
):
    """Returns list of installed offline Kiwix knowledge packs."""
    try:
        books = await client.list_offline_books()
        return NomadBooksResponse(
            status="ok",
            count=len(books),
            books=[NomadBookItem(**b) for b in books],
        )
    except Exception as exc:
        logger.error(f"Failed to list Nomad books: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list offline books: {str(exc)}",
        )


@router.get("/search", response_model=NomadSearchResponse)
async def search_nomad_vault(
    q: str = Query(..., min_length=1, max_length=500, description="Search query string"),
    limit: int = Query(5, ge=1, le=50, description="Max results per category"),
    client: NomadVaultClient = Depends(get_nomad_client),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
):
    """Performs read-only hybrid search across vector embeddings and Kiwix offline docs."""
    try:
        res = await client.hybrid_search(query=q, limit=limit)
        return NomadSearchResponse(
            status="ok",
            query=res.get("query", q),
            total_matches=res.get("total_matches", 0),
            vector_results=res.get("vector_results", []),
            document_results=res.get("document_results", []),
        )
    except Exception as exc:
        logger.error(f"Nomad search failed for query '{q}': {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Nomad search failed: {str(exc)}",
        )
