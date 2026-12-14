FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

# Avoid interactive prompts
ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    NO_COLOR=1

# Install minimal runtime dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates git && \
    rm -rf /var/lib/apt/lists/*

# Remove existing default user (ubuntu:1000) if present, then create unprivileged agent user
RUN if getent passwd 1000 >/dev/null; then userdel -r $(getent passwd 1000 | cut -d: -f1) 2>/dev/null || true; fi && \
    if getent group 1000 >/dev/null; then groupdel $(getent group 1000 | cut -d: -f1) 2>/dev/null || true; fi && \
    groupadd -g 1000 agent && \
    useradd -u 1000 -g agent -m -s /bin/bash agent && \
    mkdir -p /workspace /home/agent/.local /home/agent/.cache && \
    chown -R agent:agent /workspace /home/agent

# Copy OpenCode v2.2.6 binary
COPY --chown=root:root opencode /usr/local/bin/opencode
RUN chmod 755 /usr/local/bin/opencode

# Set execution defaults
USER agent
WORKDIR /workspace

ENTRYPOINT ["/usr/local/bin/opencode"]
CMD ["acp"]
