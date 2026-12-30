"""The fastembed adapter and its wiring, with the model replaced by a stub."""

from collections.abc import Iterable, Iterator

import pytest

from fallinbrain.core.config import Settings
from fallinbrain.domain.memory import EMBEDDING_DIMENSION
from fallinbrain.embeddings import build_embedder
from fallinbrain.embeddings import fastembed as adapter


class StubModel:
    loads = 0

    def __init__(self, model_name: str, cache_dir: str | None = None) -> None:
        StubModel.loads += 1
        self.dimension = 3 if model_name == "tiny" else EMBEDDING_DIMENSION

    def embed(self, documents: list[str]) -> Iterator[list[float]]:
        for index, _ in enumerate(documents):
            yield [float(index)] * self.dimension

    def query_embed(self, query: str) -> Iterable[list[float]]:
        return [[0.5] * self.dimension]


@pytest.fixture(autouse=True)
def stub(monkeypatch: pytest.MonkeyPatch) -> None:
    StubModel.loads = 0
    monkeypatch.setattr(adapter, "TextEmbedding", StubModel)


def test_loads_once_and_lazily() -> None:
    embedder = adapter.FastEmbedEmbedder("BAAI/bge-small-en-v1.5")
    assert embedder.embed([]) == []
    assert StubModel.loads == 0

    first, second = embedder.embed(["a", "b"])
    query = embedder.embed_query("q")

    assert StubModel.loads == 1
    assert len(first) == EMBEDDING_DIMENSION and second[0] == 1.0
    assert query[0] == 0.5


def test_rejects_a_model_of_the_wrong_size() -> None:
    with pytest.raises(ValueError, match="384"):
        adapter.FastEmbedEmbedder("tiny").embed(["a"])


def test_build_embedder_follows_settings() -> None:
    assert build_embedder(Settings(embeddings="none")) is None
    assert isinstance(build_embedder(Settings()), adapter.FastEmbedEmbedder)
