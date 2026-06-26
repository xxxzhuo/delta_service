"""FastAPI entrypoint for the repair request MVP backend.

The app starts the API service, initializes the lightweight SQLite schema, and
exposes all public and internal routes used by the mini program, split browser
portals (dispatcher vs admin vs engineer), and local integration tests.

When ``worker.mode`` is ``embedded`` the API process also starts a lightweight
background worker loop. This keeps local and small single-service deployments
from requiring a second manually started process while preserving the same
database-backed job behavior used by the standalone worker.

When the ``ops-web`` directory is present next to ``backend/`` (normal repo
layout), this module also mounts the static dispatcher, admin, engineer, and
browser customer portals at their configured ``server.*_base_path`` values. That
keeps direct Uvicorn runs aligned with Docker/Caddy deployments, including
same-domain subpath deployments such as ``/custom_request/customer``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
import time
import uuid

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import get_settings
from app.core.logging_config import configure_json_logging, request_id_var
from app.core.metrics import http_metrics
from app.core.protection import rate_limiter
from app.api.routes_auth import router as auth_router
from app.api.routes_engineer import router as engineer_router
from app.api.routes_ops import router as ops_router
from app.api.routes_public import health_router, router as public_router
from app.api.routes_wecom import router as wecom_router
from app.db.session import init_db
from worker.runner import run_once as run_worker_once


logger = logging.getLogger(__name__)

PROTECTION_EXEMPT_PATHS = {'/health', '/metrics'}


def _normalize_mount_path(path: str) -> str:
    """Return a FastAPI mount path with one leading slash and no trailing slash."""

    normalized = (path or '/').strip()
    if not normalized.startswith('/'):
        normalized = '/' + normalized
    return normalized.rstrip('/') or '/'


def _normalize_service_root_path(api_base_path: str) -> str:
    """Return the user-facing service root that owns a configured API path.

    Gateway deployments expose all Delta pages below one namespace, for example
    `/customer_request/api`, `/customer_request/ops`, and `/customer_request/admin`.
    The homepage entry button lands on `/customer_request/`; this helper derives
    that namespace from `server.api_base_path` so the root entry follows path
    configuration changes without adding another deployment variable.
    """

    api_path = _normalize_mount_path(api_base_path)
    if api_path == '/api':
        return '/'
    if api_path.endswith('/api'):
        return api_path[:-len('/api')] or '/'
    return api_path


def _resolve_static_repo_root(module_file: Path) -> Path:
    """Return the directory that contains `ops-web/` and `customer-web/`.

    Local source runs place `app/main.py` under `backend/app/`, so the static
    portals live three parents up at the repository root. The Docker image,
    however, copies backend code into `/app/app` and static assets into
    `/app/ops-web` plus `/app/customer-web`. This helper tries the source-tree
    root first, then falls back to the container layout so both execution modes
    share the same mount code.
    """

    resolved = module_file.resolve()
    source_tree_root = resolved.parents[2]
    container_root = resolved.parents[1]

    # Container images copy backend code into `/app/app/main.py`, while source
    # checkouts keep it at `<repo>/backend/app/main.py`. Use the path shape as a
    # deterministic fallback when the candidate directories are not available on
    # the current filesystem, such as in unit tests that only pass synthetic
    # paths.
    if resolved.parent.name == 'app' and resolved.parent.parent.name == 'app':
        return container_root

    candidate_roots = [source_tree_root, container_root]
    for candidate in candidate_roots:
        if (candidate / 'ops-web').is_dir() or (candidate / 'customer-web').is_dir():
            return candidate
    return source_tree_root


def _mount_ops_web_static(app: FastAPI, repo_root: Path, settings) -> None:
    """Serve ``ops-web`` from the API process when Caddy is not in use.

    Mirrors the path layout produced by ``tools/render_caddyfile.py`` using the
    configured portal base paths. Shared files are mounted under each portal's
    namespace so static HTML can use relative paths and remain portable below a
    company home page prefix.
    """

    ops_web = repo_root / 'ops-web'
    if not ops_web.is_dir():
        return

    styles = ops_web / 'styles.css'
    admin_styles = ops_web / 'admin' / 'styles.css'
    engineer_styles = ops_web / 'engineer' / 'styles.css'
    service_root_path = _normalize_service_root_path(settings.server.api_base_path)
    ops_path = _normalize_mount_path(settings.server.ops_base_path)
    admin_path = _normalize_mount_path(settings.server.admin_base_path)
    engineer_path = _normalize_mount_path(settings.server.engineer_base_path)

    @app.get(f'{service_root_path}/')
    def service_root_index() -> FileResponse:
        """Serve the service entry page for gateway roots like `/customer_request/`."""

        return FileResponse(ops_web / 'index.html')

    @app.get(f'{service_root_path}/styles.css')
    def service_root_styles() -> FileResponse:
        """Serve shared portal styles for the service root entry page."""

        return FileResponse(styles)

    @app.get(f'{ops_path}/styles.css')
    def ops_shared_styles() -> FileResponse:
        return FileResponse(styles)

    @app.get(f'{admin_path}/styles.css')
    def admin_shared_styles() -> FileResponse:
        return FileResponse(admin_styles)

    @app.get(f'{engineer_path}/styles.css')
    def engineer_shared_styles() -> FileResponse:
        return FileResponse(engineer_styles)

    app.mount(f'{ops_path}/js', StaticFiles(directory=ops_web / 'js'), name='ops-portal-js')
    app.mount(f'{admin_path}/js', StaticFiles(directory=ops_web / 'js'), name='admin-portal-js')
    app.mount(
        ops_path,
        StaticFiles(directory=ops_web / 'dispatcher', html=True),
        name='dispatcher-portal',
    )
    app.mount(
        admin_path,
        StaticFiles(directory=ops_web / 'admin', html=True),
        name='admin-portal',
    )
    app.mount(
        engineer_path,
        StaticFiles(directory=ops_web / 'engineer', html=True),
        name='engineer-portal',
    )


def _mount_customer_web_static(app: FastAPI, repo_root: Path, settings) -> None:
    """Serve the browser customer portal (方案 B) alongside the mini program.

    Static files live under ``customer-web/`` and call the same mini-program API
    endpoints as the WeChat native pages. The mount path comes from
    ``server.customer_base_path`` so the browser portal can live below a shared
    company-service namespace.
    """

    customer_web = repo_root / 'customer-web'
    if not customer_web.is_dir():
        return

    styles = customer_web / 'styles.css'
    customer_path = _normalize_mount_path(settings.server.customer_base_path)

    @app.get(f'{customer_path}/styles.css')
    def customer_styles() -> FileResponse:
        return FileResponse(styles)

    app.mount(f'{customer_path}/js', StaticFiles(directory=customer_web / 'js'), name='customer-portal-js')
    app.mount(
        customer_path,
        StaticFiles(directory=customer_web, html=True),
        name='customer-portal',
    )


async def _embedded_worker_loop(poll_interval_seconds: int) -> None:
    """Continuously consume pending jobs from inside the API process.

    The actual job execution stays in ``worker.runner.run_once`` so embedded and
    standalone modes share one implementation. Exceptions are logged and the
    loop keeps running; otherwise one bad Delta/reference-data payload could stop
    all future automatic processing until the API restarts.
    """

    while True:
        try:
            processed = await asyncio.to_thread(run_worker_once)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('Embedded worker cycle failed')
            processed = 0

        # Drain bursts quickly after a batch produces work; sleep only when the
        # queue is empty so customer-submitted requests become visible in Ops
        # without requiring a manual run-once call.
        if processed == 0:
            await asyncio.sleep(poll_interval_seconds)


def create_app() -> FastAPI:
    """Create the FastAPI app with routes, static portals, and optional worker."""

    app = FastAPI(title='维修请求处理系统接口', version='1.0.0')
    app.add_middleware(
        CORSMiddleware,
        allow_origins=['*'],
        allow_credentials=True,
        allow_methods=['*'],
        allow_headers=['*'],
    )

    settings = get_settings()
    configure_json_logging(settings.app.log_level)

    @app.middleware('http')
    async def observability_middleware(request, call_next):
        request_id = request.headers.get('x-request-id') or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        response = None
        try:
            protection = settings.api_protection
            if request.url.path not in PROTECTION_EXEMPT_PATHS and protection.enable_rate_limit:
                forwarded_for = request.headers.get('x-forwarded-for', '')
                client_host = forwarded_for.split(',')[0].strip() or (request.client.host if request.client else 'unknown')
                limit_result = rate_limiter.check(
                    client_host,
                    limit=protection.rate_limit_per_minute,
                    window_seconds=60,
                )
                if not limit_result.allowed:
                    response = JSONResponse(
                        {'detail': '请求过于频繁，请稍后再试'},
                        status_code=429,
                        headers={'Retry-After': str(limit_result.retry_after_seconds)},
                    )
                else:
                    response = await asyncio.wait_for(call_next(request), timeout=protection.timeout_seconds)
            else:
                response = await asyncio.wait_for(call_next(request), timeout=settings.api_protection.timeout_seconds)
            status_code = response.status_code
            response.headers['X-Request-ID'] = request_id
            return response
        except TimeoutError:
            status_code = 504
            response = JSONResponse({'detail': '请求处理超时，请稍后重试'}, status_code=status_code)
            response.headers['X-Request-ID'] = request_id
            return response
        finally:
            route = getattr(request.scope.get('route'), 'path', request.url.path)
            latency_ms = (time.perf_counter() - started) * 1000
            http_metrics.record(
                method=request.method,
                route=str(route),
                status_code=status_code,
                latency_ms=latency_ms,
            )
            if settings.observability.enable_request_log:
                path_params = request.path_params if hasattr(request, 'path_params') else {}
                logger.info(
                    'http_request',
                    extra={
                        'event': 'http_request',
                        'request_id': request_id,
                        'method': request.method,
                        'path': request.url.path,
                        'route': str(route),
                        'status_code': status_code,
                        'latency_ms': round(latency_ms, 3),
                        'request_path_params': dict(path_params),
                        'request_id_param': path_params.get('request_id'),
                        'work_order_id': path_params.get('work_order_id'),
                    },
                )
            request_id_var.reset(token)

    @app.on_event('startup')
    async def on_startup() -> None:
        # The MVP uses create_all so a new machine can start immediately.
        init_db()
        if settings.worker.mode == 'embedded':
            app.state.embedded_worker_task = asyncio.create_task(
                _embedded_worker_loop(settings.worker.poll_interval_seconds),
            )

    @app.on_event('shutdown')
    async def on_shutdown() -> None:
        task = getattr(app.state, 'embedded_worker_task', None)
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    Path(settings.storage.upload_dir).mkdir(parents=True, exist_ok=True)
    app.mount(settings.storage.public_upload_path, StaticFiles(directory=settings.storage.upload_dir), name='public-uploads')
    repo_root = _resolve_static_repo_root(Path(__file__))
    _mount_ops_web_static(app, repo_root, settings)
    _mount_customer_web_static(app, repo_root, settings)

    api_base_path = _normalize_mount_path(settings.server.api_base_path)
    app.include_router(health_router)
    app.include_router(public_router, prefix=api_base_path)
    app.include_router(auth_router, prefix=api_base_path)
    app.include_router(ops_router, prefix=api_base_path)
    app.include_router(engineer_router, prefix=api_base_path)
    app.include_router(wecom_router, prefix=api_base_path)
    return app
