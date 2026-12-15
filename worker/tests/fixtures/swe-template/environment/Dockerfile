# === BEGIN realm base (do not edit) ===
FROM python:3.12-slim
WORKDIR /app
# === END realm base ===

# === task dependencies (edit me) ===
# Install what the tests need before the repo is copied in.

# === BEGIN realm repo setup (do not edit) ===
COPY repo/ /app/
RUN git init -q && git add -A && git clean -Xfd
# === END realm repo setup ===

COPY media/ /media/
COPY skills/ /opt/helix-skills/
