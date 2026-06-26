"""Optional live smoke tests for OpenAI-compatible Delta LLM configuration.

The normal Delta suite uses ``FakeLLMClient`` so local development and CI never
depend on a paid or networked model.  This file is deliberately env-gated: when
an operator wants to verify Qwen3.6/Qwen3.7 or another OpenAI-compatible gateway,
they can export the same ``REPAIR_LLM_*`` variables used by deployment and run
this single test.
"""

from __future__ import annotations

import os

import pytest

from semantic_kernel_lite.llm.openai_compatible import OpenAICompatibleLLMClient
from semantic_kernel_lite.types import LLMRequest


def _missing_live_config() -> list[str]:
    """Return missing environment variables needed for an actual API call."""

    required = [
        'REPAIR_RUN_LLM_LIVE_SMOKE',
        'REPAIR_LLM_BASE_URL',
        'REPAIR_LLM_API_KEY',
        'REPAIR_LLM_MODEL',
    ]
    return [name for name in required if not os.environ.get(name)]


@pytest.mark.skipif(_missing_live_config(), reason='set REPAIR_RUN_LLM_LIVE_SMOKE=1 and REPAIR_LLM_* to run live LLM smoke')
def test_openai_compatible_llm_live_smoke_returns_json() -> None:
    """Verify that the deployment LLM API fields can produce strict JSON."""

    client = OpenAICompatibleLLMClient(
        base_url=os.environ['REPAIR_LLM_BASE_URL'],
        api_key=os.environ['REPAIR_LLM_API_KEY'],
        model=os.environ['REPAIR_LLM_MODEL'],
        timeout_seconds=float(os.environ.get('REPAIR_LLM_TIMEOUT_SECONDS', '60')),
    )

    response = client.complete_json(
        LLMRequest(
            task='live_smoke',
            system_prompt='Return strict JSON only. Do not include markdown.',
            user_payload={
                'description': '左下摆臂球头磨损，减震器漏油',
                'schema': {'confirmed_issue': 'string', 'repair_plan': 'string'},
            },
        )
    )

    assert response.provider == 'openai_compatible'
    assert response.model == os.environ['REPAIR_LLM_MODEL']
    assert isinstance(response.content, dict)
    assert response.content
