import httpx

from .config import config


class EmbeddingUnavailableError(Exception):
    """Plain-Python exception (no FastAPI import in this module) -- raised on
    connection error, timeout, non-2xx, or a missing "embedding" key."""


class EmbeddingClient:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def embed(self, text: str) -> list[float]:
        """Mirrors meeting-system/app/run_lifecycle.py's call_ollama_embeddings
        (same endpoint shape: singular-text /api/embeddings with a "prompt"
        field, returns {"embedding": [...]}) rather than the newer batch
        /api/embed endpoint, to stay consistent with what's already proven
        against the shared Ollama instance. Does not itself validate vector
        length -- callers check len(vector) == config.embedding_dim."""
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            response = httpx.post(
                f"{self.base_url}/api/embeddings",
                # stream:false 對真正的 Ollama 沒有影響（向量本來就是一整份回應）；經過運算中心 Gateway 時，
                # 它會依這個旗標決定要不要當串流處理，明講比較穩。
                json={"model": self.model, "prompt": text, "stream": False},
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            embedding = response.json().get("embedding")
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailableError(f"Ollama embedding call failed: {exc}") from exc
        if not embedding:
            raise EmbeddingUnavailableError("Ollama response did not contain an embedding")
        return [float(value) for value in embedding]


# Module-level singleton; snapshot_service/query_service import this name and
# call .embed(). Tests monkeypatch/replace this module attribute with a
# FakeEmbeddingClient.
embedding_client = EmbeddingClient(config.ollama_url, config.ollama_api_key, config.embedding_model, config.embedding_timeout_seconds)
