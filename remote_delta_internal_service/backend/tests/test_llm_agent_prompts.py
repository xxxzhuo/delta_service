from __future__ import annotations

from delta_customer_request.core.open_stages.history import _history_selection_prompt
from delta_customer_request.core.open_stages.issue import _issue_system_prompt
from delta_customer_request.core.open_stages.material import _material_selection_prompt
from delta_customer_request.core.open_stages.material_relevance import _material_relevance_prompt


def test_open_stage_prompts_keep_professional_json_fact_contracts() -> None:
    prompts = [
        _history_selection_prompt(),
        _issue_system_prompt('concise'),
        _material_relevance_prompt(),
        _material_selection_prompt(),
    ]

    for prompt in prompts:
        assert '矿用防爆电动车' in prompt
        assert 'JSON' in prompt
        assert '思考过程' in prompt

    assert '车型' in prompts[0]
    assert '车架号' in prompts[0]
    assert 'confirmed' in prompts[1]
    assert 'probable' in prompts[1]
    assert 'needs_on_site_check' in prompts[1]
    assert '服务于当前故障和维修动作' in prompts[2]
    assert '只能从 candidates 中选择' in prompts[3]
