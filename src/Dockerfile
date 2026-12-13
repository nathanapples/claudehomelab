FROM debian:trixie-slim
ARG CLAUDE_CHANNEL=stable
ARG CLAUDE_VERSION=
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg python3 git jq less procps \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://downloads.claude.ai/keys/claude-code.asc -o /etc/apt/keyrings/claude-code.asc \
 && gpg --show-keys --with-colons /etc/apt/keyrings/claude-code.asc | grep -q '31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE' \
 && echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/${CLAUDE_CHANNEL} ${CLAUDE_CHANNEL} main" > /etc/apt/sources.list.d/claude-code.list \
 && apt-get update \
 && if [ -n "${CLAUDE_VERSION}" ]; then apt-get install -y --no-install-recommends "claude-code=${CLAUDE_VERSION}*"; else apt-get install -y --no-install-recommends claude-code; fi \
 && claude --version \
 && rm -rf /var/lib/apt/lists/* /root/.gnupg
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker
RUN printf '#!/bin/sh\nexec python3 /opt/rc/supervisor.py setup "$@"\n' > /usr/local/bin/rc-setup \
 && printf '#!/bin/sh\nexec python3 /opt/rc/supervisor.py pve "$@"\n' > /usr/local/bin/pve \
 && chmod +x /usr/local/bin/rc-setup /usr/local/bin/pve
EXPOSE 8099
CMD ["python3", "/opt/rc/supervisor.py"]
