"""Internal workflow stage library for `delta_customer_request`.

This package contains deterministic business stages that were originally built
for the standalone case runner.  It is now an internal implementation detail of
the service package; external backends should import `process_customer_request`
from `delta_customer_request` instead of importing this package directly.
"""

__all__: list[str] = []
