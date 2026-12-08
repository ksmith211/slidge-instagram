FROM golang:1.26-bookworm AS meta-builder
ENV GOEXPERIMENT=jsonv2
WORKDIR /build
COPY instagram_backend/go.mod instagram_backend/go.sum ./
RUN go mod download
COPY instagram_backend/*.go ./
RUN CGO_ENABLED=0 go build -o /instagram-backend .

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        git \
        libffi-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
ENV UV_PROJECT_ENVIRONMENT=/venv
ENV PATH="/venv/bin:$PATH"

RUN uv venv /venv

COPY pyproject.toml README.md AGENTS.md ./
COPY slidge_instagram ./slidge_instagram

RUN uv pip install --python /venv/bin/python .

FROM python:3.12-slim-bookworm AS runtime

ENV PATH="/venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1
STOPSIGNAL SIGINT

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        libmagic1 \
        media-types \
        shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

RUN addgroup --system --gid 10000 slidge \
    && adduser --system --uid 10000 --ingroup slidge --home /var/lib/slidge slidge

WORKDIR /var/lib/slidge

USER slidge

COPY --from=builder /venv /venv
COPY --from=meta-builder /instagram-backend /usr/local/bin/instagram-backend

ENTRYPOINT ["slidge-instagram"]
