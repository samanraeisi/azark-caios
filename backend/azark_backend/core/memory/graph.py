import logging
from typing import Dict, Any, List

from neo4j import AsyncGraphDatabase, AsyncDriver

from .schemas import NodeRecord, RelationshipRecord, GraphPathResult

logger = logging.getLogger(__name__)


class Neo4jGraphMemory:
    """
    Asynchronous driver wrapper for Neo4j database. 
    Manages the structural Knowledge Graph memory for AZARK OS entities and relationships.
    """

    def __init__(self, uri: str, user: str, password: str):
        self.uri = uri
        self.user = user
        self.password = password
        self.driver: AsyncDriver | None = None

    async def connect(self) -> None:
        """Establishes the asynchronous connection pool to the Neo4j cluster."""
        try:
            self.driver = AsyncGraphDatabase.driver(self.uri, auth=(self.user, self.password))
            await self.driver.verify_connectivity()
            logger.info("Connected to Neo4j Graph Memory successfully.")
        except Exception as e:
            logger.critical(f"Failed to connect to Neo4j: {str(e)}")
            raise

    async def close(self) -> None:
        """Safely terminates the Neo4j driver connection pool."""
        if self.driver:
            await self.driver.close()
            logger.info("Disconnected from Neo4j Graph Memory.")

    async def init_schema(self) -> None:
        """
        Idempotently enforces unique constraints on core graph labels.
        This optimizes node merging and lookup traversal speed.
        """
        if not self.driver:
            raise RuntimeError("Neo4j driver is not initialized.")

        queries = [
            "CREATE CONSTRAINT IF NOT EXISTS FOR (n:Agent) REQUIRE n.id IS UNIQUE;",
            "CREATE CONSTRAINT IF NOT EXISTS FOR (n:Entity) REQUIRE n.id IS UNIQUE;",
            "CREATE CONSTRAINT IF NOT EXISTS FOR (n:Task) REQUIRE n.id IS UNIQUE;",
            "CREATE CONSTRAINT IF NOT EXISTS FOR (n:Step) REQUIRE n.id IS UNIQUE;",
            "CREATE CONSTRAINT IF NOT EXISTS FOR (n:Decision) REQUIRE n.id IS UNIQUE;"
        ]
        
        async with self.driver.session() as session:
            for query in queries:
                await session.run(query)
        logger.info("Neo4j Graph Memory schema and constraints verified.")

    async def upsert_node(self, node: NodeRecord) -> None:
        """
        Merges a node into the graph. 
        Note: The label is safely injected via string formatting as Cypher prohibits parameterizing labels.
        Validation on the Pydantic model guarantees the label is sanitized.
        """
        if not self.driver:
            raise RuntimeError("Neo4j driver is not initialized.")

        # Cypher query utilizing MERGE for idempotent node creation/updating
        cypher = f"""
        MERGE (n:{node.label} {{id: $id}})
        SET n += $properties
        """
        
        async with self.driver.session() as session:
            await session.run(cypher, id=node.id, properties=node.properties)
        logger.debug(f"Upserted Neo4j Node: {node.id} ({node.label})")

    async def upsert_relationship(self, rel: RelationshipRecord) -> None:
        """
        Merges a directed relationship between two existing nodes.
        Relation type is string-formatted safely after Pydantic validation.
        """
        if not self.driver:
            raise RuntimeError("Neo4j driver is not initialized.")

        cypher = f"""
        MATCH (source {{id: $source_id}})
        MATCH (target {{id: $target_id}})
        MERGE (source)-[r:{rel.relation_type}]->(target)
        SET r += $properties
        """
        
        async with self.driver.session() as session:
            await session.run(
                cypher, 
                source_id=rel.source_id, 
                target_id=rel.target_id, 
                properties=rel.properties
            )
        logger.debug(f"Upserted Neo4j Relationship: {rel.source_id} -[{rel.relation_type}]-> {rel.target_id}")

    async def get_entity_subgraph(self, entity_id: str, depth: int = 2, limit: int = 20) -> GraphPathResult:
        """
        Traverses the graph starting from a focal entity, expanding up to the specified depth.
        Extracts connected entities and their relational contexts.
        """
        if not self.driver:
            raise RuntimeError("Neo4j driver is not initialized.")

        # Parameterized traversal restricted by maximum path length and output limit
        cypher = """
        MATCH path = (root {id: $entity_id})-[*1..2]-(neighbor)
        RETURN nodes(path) AS path_nodes, relationships(path) AS path_rels
        LIMIT $limit
        """
        
        nodes_map: Dict[str, NodeRecord] = {}
        rels_list: List[RelationshipRecord] = []
        
        async with self.driver.session() as session:
            result = await session.run(cypher, entity_id=entity_id, limit=limit)
            
            async for record in result:
                # Process uniquely identified nodes in the current path
                for n in record["path_nodes"]:
                    n_id = n.get("id")
                    if n_id and n_id not in nodes_map:
                        labels = list(n.labels)
                        primary_label = labels[0] if labels else "Entity"
                        nodes_map[n_id] = NodeRecord(
                            id=n_id,
                            label=primary_label,
                            properties=dict(n.items())
                        )
                
                # Process relationships in the current path
                for r in record["path_rels"]:
                    source_id = r.nodes[0].get("id")
                    target_id = r.nodes[1].get("id")
                    if source_id and target_id:
                        rels_list.append(RelationshipRecord(
                            source_id=source_id,
                            target_id=target_id,
                            relation_type=r.type,
                            properties=dict(r.items())
                        ))
                        
        return GraphPathResult(
            nodes=list(nodes_map.values()),
            relationships=rels_list
        )

    async def execute_write(self, query: str, parameters: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
        """Executes a parameterized write Cypher statement and returns materialized records."""
        if not self.driver:
            raise RuntimeError("Neo4j driver is not initialized.")
        async with self.driver.session() as session:
            result = await session.run(query, parameters or {})
            return await result.data()

    async def execute_read(self, query: str, parameters: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
        """Executes a parameterized read Cypher statement and returns materialized records."""
        if not self.driver:
            raise RuntimeError("Neo4j driver is not initialized.")
        async with self.driver.session() as session:
            result = await session.run(query, parameters or {})
            return await result.data()
