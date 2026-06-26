from __future__ import annotations

import json
import logging

from app.core.logging_config import JsonFormatter, request_id_var


def test_json_formatter_includes_request_id_and_extra_fields() -> None:
    token = request_id_var.set('req-123')
    try:
        record = logging.LogRecord(
            name='app.test',
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg='hello',
            args=(),
            exc_info=None,
        )
        record.event = 'unit_test'
        record.work_order_id = 42

        payload = json.loads(JsonFormatter().format(record))

        assert payload['message'] == 'hello'
        assert payload['level'] == 'INFO'
        assert payload['request_id'] == 'req-123'
        assert payload['event'] == 'unit_test'
        assert payload['work_order_id'] == 42
    finally:
        request_id_var.reset(token)
