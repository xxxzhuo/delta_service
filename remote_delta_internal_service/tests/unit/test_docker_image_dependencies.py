"""Regression tests for Delta's Docker image dependency wiring.

The backend image is built from the parent `projects/` directory so it can
install sibling repositories that are not published to an index during early
deployment. These tests keep that contract visible without requiring a slow
Docker build in unit-test runs.
"""

from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_backend_dockerfile_installs_local_semantic_extra_and_jdy_client() -> None:
    """The Docker image must include local-model and Jiandaoyun client deps."""

    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text()

    assert "ARG TORCH_PACKAGE=torch==2.5.1" in dockerfile
    assert "ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu" in dockerfile
    assert 'pip install --no-cache-dir --index-url "${TORCH_INDEX_URL}"' in dockerfile
    assert '"${TORCH_PACKAGE}" "Jinja2>=3.1.6"' in dockerfile
    assert "COPY semantic-kernel-lite /deps/semantic-kernel-lite" in dockerfile
    assert 'pip install --no-cache-dir "/deps/semantic-kernel-lite[st]"' in dockerfile
    assert "COPY jdy-client /deps/jdy-client" in dockerfile
    assert "pip install --no-cache-dir /deps/jdy-client" in dockerfile


def test_compose_passes_torch_package_build_arg() -> None:
    """Compose should preserve the CPU-friendly PyTorch default for both images."""

    compose = (REPO_ROOT / "deploy" / "docker-compose.yml").read_text()

    assert "TORCH_PACKAGE: ${TORCH_PACKAGE:-torch==2.5.1}" in compose
    assert "TORCH_INDEX_URL: ${TORCH_INDEX_URL:-https://download.pytorch.org/whl/cpu}" in compose


def test_deploy_start_preflights_required_sibling_repositories() -> None:
    """Missing sibling repos should fail fast before Docker uploads context."""

    start_script = (REPO_ROOT / "deploy" / "start.sh").read_text()

    assert "for sibling_repo in wecom-notify semantic-kernel-lite jdy-client" in start_script
    assert '"$SERVICES_DIR/$sibling_repo/pyproject.toml"' in start_script
