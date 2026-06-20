"""Shared provider builders for Delta open-stage implementations."""

from __future__ import annotations

from delta_customer_request.config import ServiceConfig
from semantic_kernel_lite.config import EmbeddingSettings, LLMSettings, create_embedding_provider, create_llm_client


def embedding_provider(config: ServiceConfig):
    """Build the configured embedding provider through semantic-kernel-lite."""

    semantic = config.semantic
    return create_embedding_provider(EmbeddingSettings(provider=semantic.embedding_provider, model=semantic.embedding_model))


def llm_client(config: ServiceConfig):
    """Build the configured JSON LLM client through semantic-kernel-lite."""

    llm = config.llm
    return create_llm_client(
        LLMSettings(
            provider=llm.provider,
            model=llm.model,
            base_url=llm.base_url,
            api_key=llm.api_key,
            timeout_seconds=llm.timeout_seconds,
        )
    )
