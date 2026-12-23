FROM m.daocloud.io/docker.io/node:22-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend_react/package.json frontend_react/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund

COPY frontend_react/ ./
RUN NODE_OPTIONS=--max-old-space-size=4096 npm run build


FROM m.daocloud.io/docker.io/python:3.11-slim

ENV PYTHONUNBUFFERED=1
ENV PORT=11800
ENV DJANGO_DEBUG=false

WORKDIR /app

ARG APT_MIRROR=deb.debian.org
RUN apt_mirror="${APT_MIRROR#http://}"; apt_mirror="${apt_mirror#https://}"; apt_mirror="${apt_mirror%/}"; \
    if [ -n "$apt_mirror" ] && [ "$apt_mirror" != "deb.debian.org" ]; then \
        for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list; do \
            if [ -f "$f" ]; then \
                sed -i "s|deb\.debian\.org|${apt_mirror}|g; s|security\.debian\.org|${apt_mirror}|g" "$f"; \
            fi; \
        done; \
    fi \
    && apt-get update -o Acquire::Retries=3 \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=3 ffmpeg libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

COPY . .

COPY --from=frontend-builder /frontend/dist/index.html /app/templates/index.html
COPY --from=frontend-builder /frontend/dist/ /app/static/
RUN rm -f /app/static/index.html && chmod +x /app/start.sh

ARG ODOC_BUILD_VERSION=unknown
ARG ODOC_BUILD_COMMIT=unknown
ENV ODOC_BUILD_VERSION=${ODOC_BUILD_VERSION}
ENV ODOC_BUILD_COMMIT=${ODOC_BUILD_COMMIT}
LABEL org.opencontainers.image.version=${ODOC_BUILD_VERSION}
LABEL org.opencontainers.image.revision=${ODOC_BUILD_COMMIT}

EXPOSE 11800

CMD ["./start.sh"]
