"""Plan generation services used by the background worker.

The MVP starts with a deterministic mock generator that always returns three
plans. The module is isolated behind a service class so future integrations with
files, APIs, Python scripts, or LLMs only need to replace one implementation.
`build_plan_generator()` is the runtime switch that keeps mock mode as the
default while allowing deployments to opt into the vendored Delta processor.
"""

from __future__ import annotations

from app.core.config import Settings


class MockPlanGenerator:
    """Generate deterministic A/B/C plans from configuration.

    The current MVP ignores the request payload on purpose. This keeps testing
    simple while preserving the exact data shape expected by the review page and
    work order service.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def generate(self, request_payload: dict) -> list[dict]:
        """Return three configured plans for a request.

        Parameters
        ----------
        request_payload:
            The original request content. It is accepted now so the future real
            implementation can use the same method signature without API changes.
        """

        return [plan.model_dump() for plan in self.settings.mock_processor.plans]


def build_plan_generator(settings: Settings):
    """Return the configured plan generator for API-triggered and worker runs.

    Mock mode stays the default to avoid requiring reference Excel files in
    existing deployments. When `delta_processor.enabled` and `mode == "delta"`
    are both set, the real Delta generator is imported lazily so environments
    that only use the mock path do not pay the dependency/import cost.
    """

    if settings.delta_processor.enabled and settings.delta_processor.mode == 'delta':
        from app.services.delta_processor import DeltaPlanGenerator

        return DeltaPlanGenerator(settings)
    return MockPlanGenerator(settings)
