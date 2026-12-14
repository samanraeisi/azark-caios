import os
import chromadb
from chromadb.utils import embedding_functions
from typing import Any, Dict, List, Optional

from core.memory.interfaces import IMemoryStore

class ChromaLongTermMemory(IMemoryStore):
    """
    Production-ready Long-Term Memory using ChromaDB for local vector storage.
    Handles semantic search and document embeddings seamlessly.
    """
    
    def __init__(self, persist_directory: str = "./azark_data/vector_db"):
        """
        Initializes the ChromaDB client. Ensures data is persisted to disk
        to survive OS reboots.
        """
        # Ensure the persistence directory exists
        os.makedirs(persist_directory, exist_ok=True)
        
        self._client = chromadb.PersistentClient(path=persist_directory)
        
        # Using a lightweight, fast, local embedding model
        self._embedding_fn = embedding_functions.DefaultEmbeddingFunction()
        
        # Get or create the core memory collection
        self._collection = self._client.get_or_create_collection(
            name="azark_core_memory",
            embedding_function=self._embedding_fn
        )

    def store(self, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        """
        Embeds and stores text data (value) into the vector database.
        """
        # Value must be a string for embedding
        document = str(value)
        
        self._collection.upsert(
            documents=[document],
            metadatas=[metadata or {}],
            ids=[key]
        )
        print(f"[ChromaDB] Vectorized and stored natively: {key}")

    def retrieve(self, query: str, limit: int = 5) -> List[Any]:
        """
        Performs a similarity search using Cosine Distance.
        Returns the closest semantic matches.
        """
        print(f"[ChromaDB] Executing local semantic search for: '{query}'")
        
        results = self._collection.query(
            query_texts=[query],
            n_results=limit
        )
        
        # Format the raw ChromaDB output into a cleaner structure
        formatted_results = []
        if results and results['documents'] and results['documents'][0]:
            for i in range(len(results['documents'][0])):
                formatted_results.append({
                    "id": results['ids'][0][i],
                    "content": results['documents'][0][i],
                    "metadata": results['metadatas'][0][i] if results['metadatas'] else {},
                    "distance": results['distances'][0][i] if 'distances' in results else None
                })
                
        return formatted_results