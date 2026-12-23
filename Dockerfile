FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src src
COPY data data
RUN uv sync --frozen --no-dev
USER nobody
ENV PATH="/app/.venv/bin:$PATH"
