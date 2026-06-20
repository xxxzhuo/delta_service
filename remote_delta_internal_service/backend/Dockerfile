# Backend image for the repair request MVP.
# Build context must be the parent ``services/`` directory so the sibling
# checkout ``wecom-notify/``, ``semantic-kernel-lite/``, and ``jdy-client/``
# are available (see deploy/docker-compose.yml).
#
# `PYTHON_IMAGE`, `TORCH_PACKAGE`, and `TORCH_INDEX_URL` are build args so
# deployment hosts can use a registry mirror and choose CPU/GPU PyTorch wheels
# explicitly (see `deploy/docker-compose.yml` and `deploy/.env`).
#
# The API process also serves `ops-web/` and `customer-web/` directly when the
# service runs without a separate static server. Keep those directories in the
# image alongside `/app` so subpath deployments such as `/customer_request/ops`
# work through the same container that owns the API routes.
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
ARG TORCH_PACKAGE=torch==2.6.0
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
ENV PIP_DEFAULT_TIMEOUT=300 PIP_RETRIES=10

WORKDIR /app
COPY wecom-notify /deps/wecom-notify
RUN pip install --timeout 300 --retries 10 --no-cache-dir /deps/wecom-notify
COPY semantic-kernel-lite /deps/semantic-kernel-lite
# Install a pinned CPU-friendly PyTorch wheel before SentenceTransformers.
# Letting pip resolve the latest torch from PyPI can pull several GB of CUDA
# wheels into a CPU deployment image. GPU deployments may override
# TORCH_PACKAGE/TORCH_INDEX_URL deliberately. Jinja2 is constrained to avoid pip
# backtracking into very old source releases during clean Docker builds.
RUN pip install --timeout 300 --retries 10 --no-cache-dir --index-url "${TORCH_INDEX_URL}" "${TORCH_PACKAGE}" "Jinja2>=3.1.6" \
    && pip install --timeout 300 --retries 10 --no-cache-dir "/deps/semantic-kernel-lite[st]"
COPY jdy-client /deps/jdy-client
RUN pip install --timeout 300 --retries 10 --no-cache-dir /deps/jdy-client
COPY delta_internal_service/backend/requirements-base.txt /app/requirements-base.txt
RUN pip install --timeout 300 --retries 10 --no-cache-dir -r /app/requirements-base.txt
COPY delta_internal_service/backend /app
COPY delta_internal_service/ops-web /app/ops-web
COPY delta_internal_service/customer-web /app/customer-web
ENV PYTHONPATH=/app
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "18080"]
