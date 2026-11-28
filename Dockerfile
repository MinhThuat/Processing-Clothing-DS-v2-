# Flat Studio — chạy batch dòng lệnh (không web). Xem docker-compose.yml.
FROM node:22-bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip curl ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*
RUN npm i -g @openai/codex @anthropic-ai/claude-code @larksuite/cli && npm cache clean --force
RUN curl -fsSL https://github.com/OpenArt-AI/cli/releases/download/v0.1.1/openart_0.1.1_linux_amd64.tar.gz \
    | tar -xz -C /usr/local/bin openart

COPY studio/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --break-system-packages -r /tmp/requirements.txt

# giữ bố cục studio/ + ../flat_studio_data như máy thật -> cron_gen.sh, batch.py không phải sửa
WORKDIR /app/studio
COPY --chown=node:node studio/ .
RUN chmod +x cron_gen.sh bin/*

ENV PYTHONUTF8=1 PYTHONIOENCODING=utf-8 TZ=Asia/Ho_Chi_Minh CODEX_SANDBOX=danger-full-access
USER node
CMD ["./cron_gen.sh"]
