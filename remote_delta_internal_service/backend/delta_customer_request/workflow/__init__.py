"""Workflow entry points for the service package."""

from __future__ import annotations

from .orchestrator import process_customer_request

__all__ = ["process_customer_request"]
