"""Backend application package for the repair request MVP.

The package contains the API layer, persistence models, domain services,
and worker-friendly helpers used by both the HTTP service and the background
processor. Keeping these modules together ensures the MVP stays easy to run
locally while still leaving clean seams for later expansion.
"""
