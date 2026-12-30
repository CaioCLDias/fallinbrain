"""Backfill embeddings for memories stored while embeddings were off (or before phase 4)."""

from fallinbrain.services.memories import embedding_text
from fallinbrain.services.ports import Embedder, MemoryRepository, Transaction

REINDEX_BATCH = 64


def reindex(
    memories: MemoryRepository, embedder: Embedder, tx: Transaction, batch: int = REINDEX_BATCH
) -> int:
    """Embed every memory that has content and no vector. Returns how many were embedded."""
    total = 0
    while pending := [memory for memory in memories.without_embedding(batch) if memory.content]:
        vectors = embedder.embed(
            [embedding_text(memory.content) for memory in pending if memory.content]
        )
        for memory, vector in zip(pending, vectors, strict=True):
            memories.set_embedding(memory.id, vector)
        tx.commit()
        total += len(pending)
    return total
