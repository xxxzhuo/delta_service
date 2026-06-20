"""Compatibility workflow entry point for `delta_customer_request`.

The primary public API lives in `delta_customer_request.service`; this module is
provided so callers can import from a conventional workflow namespace without
knowing the service-file layout.
"""

from __future__ import annotations

from ..service import process_customer_request

__all__ = ["process_customer_request"]
