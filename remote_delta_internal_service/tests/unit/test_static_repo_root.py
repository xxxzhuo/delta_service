from pathlib import Path

from app.main import _normalize_service_root_path, _resolve_static_repo_root


def test_static_repo_root_prefers_source_tree_layout() -> None:
    module_file = Path("/workspace/delta_internal_service/backend/app/main.py")

    resolved = _resolve_static_repo_root(module_file)

    assert resolved == Path("/workspace/delta_internal_service")


def test_static_repo_root_falls_back_to_container_layout() -> None:
    module_file = Path("/app/app/main.py")

    resolved = _resolve_static_repo_root(module_file)

    assert resolved == Path("/app")


def test_service_root_is_derived_from_api_namespace() -> None:
    assert _normalize_service_root_path("/customer_request/api") == "/customer_request"
    assert _normalize_service_root_path("custom_request/api/") == "/custom_request"
    assert _normalize_service_root_path("/api") == "/"
