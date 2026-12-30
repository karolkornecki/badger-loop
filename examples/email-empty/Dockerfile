FROM node:22-bookworm-slim AS agents
RUN npm install --global @openai/codex@0.180.0 opencode-ai@1.19.6

FROM python:3.12.7-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ripgrep ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=agents /usr/local/bin/ /usr/local/bin/
COPY --from=agents /usr/local/lib/node_modules/ /usr/local/lib/node_modules/
COPY pyproject.toml uv.lock README.md /build-input/
RUN pip install uv==0.13.7 && cd /build-input && \
    uv export --locked --no-emit-project --format requirements-txt --output-file /tmp/requirements.txt && \
    pip install --require-hashes -r /tmp/requirements.txt && rm -rf /build-input /tmp/requirements.txt
RUN codex --version && opencode --version && python3 -m pytest --version
