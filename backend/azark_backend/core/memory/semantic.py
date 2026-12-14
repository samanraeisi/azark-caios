import os
import uuid
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from qdrant_client import AsyncQdrantClient
from qdrant_client.http.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue

from .schemas import SemanticRecord

logger = logging.getLogger(__name__)


class QdrantSemanticMemory:
    """
    Manages asynchronous interactions with Qdrant vector database for storing
    and conducting similarity searches on agent memory embeddings (RAG capabilities).
    """

    def __init__(self, host: str = "localhost", port: int = 6333):
        self.client = AsyncQdrantClient(host=host, port=port)

    async def disconnect(self) -> None:
        """Closes the connection to the Qdrant server."""
        await self.client.close()
        logger.info("Disconnected from Qdrant Semantic Memory.")

    async def init_collection(self, collection_name: str, vector_size: Optional[int] = None) -> None:
        vector_size = int(vector_size if vector_size is not None else os.getenv('AZARK_EMBED_DIM', '1024'))
        """
        Ensures the target collection exists. If not, it creates it using Cosine Distance.
        Default vector_size 1536 corresponds to standard OpenAI or Qwen embedding dimensions.
        """
        collections_response = await self.client.get_collections()
        exists = any(col.name == collection_name for col in collections_response.collections)
        
        if not exists:
            await self.client.create_collection(
                collection_name=collection_name,
                vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE)
            )
            logger.info(f"Qdrant collection '{collection_name}' created with size {vector_size}.")
        else:
            logger.info(f"Qdrant collection '{collection_name}' already verified.")

    async def upsert_memory(self, collection_name: str, agent_id: str, vector: List[float], payload: Dict[str, Any]) -> str:
        """
        Inserts or updates a vector memory. Automatically injects agent_id and timestamp
        into the payload to ensure strict logical partitioning and chronological filtering.
        """
        point_id = str(uuid.uuid4())
        
        # Enforce payload constraints for agent isolation and temporal filtering
        payload["agent_id"] = agent_id
        if "timestamp" not in payload:
            payload["timestamp"] = datetime.now(timezone.utc).isoformat()

        point = PointStruct(
            id=point_id,
            vector=vector,
            payload=payload
        )
        
        await self.client.upsert(
            collection_name=collection_name,
            points=[point]
        )
        logger.debug(f"Upserted semantic memory point {point_id} for agent {agent_id}.")
        return point_id

    async def search_similar(
        self, 
        collection_name: str, 
        query_vector: List[float], 
        agent_id: Optional[str] = None, 
        limit: int = 5, 
        score_threshold: float = 0.7
    ) -> List[SemanticRecord]:
        """
        Executes a semantic search filtered strictly by the agent_id to prevent memory leakage between agents.
        Utilizes the modern Qdrant query_points API (v1.16.0+).
        """
        query_filter = None
        if agent_id:
            query_filter = Filter(
                must=[
                    FieldCondition(
                        key="agent_id",
                        match=MatchValue(value=agent_id)
                    )
                ]
            )

        # Replaced deprecated 'search' with 'query_points' and updated argument names
        response = await self.client.query_points(
            collection_name=collection_name,
            query=query_vector,
            query_filter=query_filter,
            limit=limit,
            score_threshold=score_threshold
        )

        records = []
        # Results are now nested inside the .points attribute of the QueryResponse object
        for res in response.points:
            point_id = uuid.UUID(res.id) if isinstance(res.id, str) else uuid.uuid4()
            records.append(SemanticRecord(
                id=point_id,
                agent_id=res.payload.get("agent_id", "unknown") if res.payload else "unknown",
                vector=[],  # Vector data is intentionally omitted from search results to save bandwidth
                payload=res.payload or {},
                salience_score=res.score
            ))
            
        return records