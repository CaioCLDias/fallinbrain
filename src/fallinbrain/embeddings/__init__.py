"""Embedding adapters. The model runs inside the server process: no memory text leaves it."""

from functools import lru_cache

from fallinbrain.core.config import Settings, get_settings
from fallinbrain.services.ports import Embedder


def build_embedder(settings: Settings) -> Embedder | None:
    if settings.embeddings == "none":
        return None
    from fallinbrain.embeddings.fastembed import FastEmbedEmbedder  # noqa: PLC0415

    return FastEmbedEmbedder(settings.embedding_model, settings.embedding_cache_dir)


@lru_cache
def get_embedder() -> Embedder | None:
    """The process-wide embedder (the model loads lazily, on the first text)."""
    return build_embedder(get_settings())
