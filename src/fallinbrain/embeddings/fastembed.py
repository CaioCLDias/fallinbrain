"""Local embeddings with fastembed (ONNX, CPU). Default model: BAAI/bge-small-en-v1.5."""

import threading
from collections.abc import Sequence

from fastembed import TextEmbedding

from fallinbrain.domain.memory import EMBEDDING_DIMENSION
from fallinbrain.services.ports import Vector


class FastEmbedEmbedder:
    def __init__(self, model: str, cache_dir: str | None = None) -> None:
        self._model_name = model
        self._cache_dir = cache_dir
        self._model: TextEmbedding | None = None
        self._lock = threading.Lock()

    def _load(self) -> TextEmbedding:
        with self._lock:
            if self._model is None:
                self._model = TextEmbedding(self._model_name, cache_dir=self._cache_dir)
            return self._model

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []
        vectors = [tuple(float(x) for x in vector) for vector in self._load().embed(list(texts))]
        if any(len(vector) != EMBEDDING_DIMENSION for vector in vectors):
            raise ValueError(f"{self._model_name} does not produce {EMBEDDING_DIMENSION} dims")
        return vectors

    def embed_query(self, text: str) -> Vector:
        """Queries get the model's retrieval instruction (bge expects it for short queries)."""
        [vector] = self._load().query_embed(text)
        return tuple(float(x) for x in vector)
