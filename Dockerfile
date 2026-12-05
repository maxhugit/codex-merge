FROM node:24-bookworm-slim
ARG CODEX_VERSION
ARG BUILD_DATE=unknown
ARG VCS_REF=development
LABEL org.opencontainers.image.title="Codex Merge" \
      org.opencontainers.image.description="Codex over SSH, with a small private status dashboard" \
      org.opencontainers.image.source="https://github.com/maxhugit/codex-merge" \
      org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.created=$BUILD_DATE \
      org.opencontainers.image.licenses="MIT"
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
      openssh-server python3 python3-websockets tmux git ca-certificates curl tini gosu iproute2 procps \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && groupadd --gid 1100 codex \
    && useradd --uid 1100 --gid codex --home-dir /home/codex --shell /bin/bash codex \
    && passwd -d codex \
    && useradd --system --no-create-home --shell /usr/sbin/nologin merge-status \
    && mkdir -p /config /workspace /run/sshd \
    && ln -s /config/home /home/codex
RUN test -n "$CODEX_VERSION" && \
    npm install --global "@openai/codex@$CODEX_VERSION" && npm cache clean --force && \
    codex --version
COPY container/ /opt/codex-merge/
RUN chmod 755 /opt/codex-merge/entrypoint.sh && \
    install -m 755 /opt/codex-merge/codex-mobile /usr/local/bin/codex-mobile && \
    cp /opt/codex-merge/sshd_config /etc/ssh/sshd_config && \
    printf 'export PATH=/usr/local/bin:$PATH\ncd /workspace\n' > /etc/profile.d/codex-merge.sh && \
    printf '{"codex":"%s","revision":"%s","built_at":"%s"}\n' \
      "$CODEX_VERSION" "$VCS_REF" "$BUILD_DATE" > /opt/codex-merge/build.json
ENV PUID=1000 PGID=1000 DASHBOARD_PORT=8080 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 22 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python3 /opt/codex-merge/healthcheck.py
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/codex-merge/entrypoint.sh"]
