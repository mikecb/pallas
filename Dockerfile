# One image, run as `web` (the server), `worker`, and `serve --http` (the tools).
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/

# git: the worker publishes approved versions to a Git repository.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Claude Code, for PALLAS_AGENT_BACKEND=claude-code (one person's login, for
# testing; STACK 9). Build with --build-arg CLAUDE_CODE=0 to leave it out.
ARG CLAUDE_CODE=1
RUN if [ "$CLAUDE_CODE" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends nodejs npm \
      && npm install -g @anthropic-ai/claude-code \
      && npm cache clean --force \
      && rm -rf /var/lib/apt/lists/* /root/.npm; \
    fi

ENV UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH \
    # The embedding model is downloaded on first use; keep it on a volume.
    FASTEMBED_CACHE_PATH=/cache/fastembed

WORKDIR /app

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra embeddings --no-install-project

COPY pallas ./pallas
RUN uv sync --frozen --no-dev --extra embeddings --no-editable

# A home of its own: Claude Code keeps its settings there.
RUN useradd --create-home --uid 1000 pallas \
    && mkdir -p /cache/fastembed /app/.pallas \
    && chown -R pallas:pallas /cache /app/.pallas
USER pallas
ENV HOME=/home/pallas

EXPOSE 8080
ENTRYPOINT ["pallas"]
CMD ["web", "--host", "0.0.0.0", "--port", "8080"]
