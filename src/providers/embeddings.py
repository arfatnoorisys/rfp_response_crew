"""Multilingual embedding provider abstraction and Google Gemini adapter."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from langchain_google_genai import GoogleGenerativeAIEmbeddings

from src.config import Settings
from src.providers.base import ProviderAuthError, ProviderResponseError
from src.providers.gemini import _map_gemini_error

DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
DEFAULT_EMBEDDING_DIMENSIONS = 768
_DEFAULT_BATCH_SIZE = 50


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Minimal interface for multilingual text embedding providers."""

    model_name: str
    dimensions: int
    fingerprint: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of document texts into fixed-dimension vectors."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed a single search query into a fixed-dimension vector."""
        ...


class GeminiEmbeddingProvider:
    """Google Gemini multilingual embedding adapter (gemini-embedding-001)."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
        batch_size: int = _DEFAULT_BATCH_SIZE,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._api_key = api_key
        self.model_name = model_name
        self.dimensions = dimensions
        self.fingerprint = f"gemini:{model_name}:{dimensions}"
        self._batch_size = max(1, batch_size)
        self._client_factory = client_factory or GoogleGenerativeAIEmbeddings

    @classmethod
    def from_settings(cls, settings: Settings) -> GeminiEmbeddingProvider:
        """Build a GeminiEmbeddingProvider from typed application Settings."""
        api_key = settings.google_api_key.get_secret_value() if settings.google_api_key else None
        return cls(
            api_key=api_key,
            model_name=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )

    def _build_client(self) -> Any:
        if not self._api_key:
            raise ProviderAuthError("GOOGLE_API_KEY is not configured.", provider="gemini")
        return self._client_factory(
            model=self.model_name,
            google_api_key=self._api_key,  # type: ignore[call-arg]
            output_dimensionality=self.dimensions,
        )

    def _validate_vector(self, vec: list[float]) -> list[float]:
        if len(vec) != self.dimensions:
            raise ProviderResponseError(
                f"Expected {self.dimensions}-dim embedding from {self.model_name}, got {len(vec)}.",
                provider="gemini",
            )
        return [float(v) for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed document texts in batches and validate output dimensions."""
        if not texts:
            return []
        client = self._build_client()
        vectors: list[list[float]] = []
        try:
            for i in range(0, len(texts), self._batch_size):
                batch = texts[i : i + self._batch_size]
                batch_vectors = client.embed_documents(batch)
                if len(batch_vectors) != len(batch):
                    raise ProviderResponseError(
                        f"Expected {len(batch)} embeddings, got {len(batch_vectors)}.",
                        provider="gemini",
                    )
                vectors.extend(self._validate_vector(vec) for vec in batch_vectors)
            return vectors
        except Exception as exc:
            raise _map_gemini_error(exc) from exc

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query string and validate output dimensions."""
        client = self._build_client()
        try:
            vec = client.embed_query(text)
            return self._validate_vector(vec)
        except Exception as exc:
            raise _map_gemini_error(exc) from exc
