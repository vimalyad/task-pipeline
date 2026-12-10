# === BEGIN realm base (do not edit) ===
FROM --platform=linux/amd64 ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl xz-utils git patch ripgrep fd-find jq \
        python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/* \
 && ln -sf /usr/bin/fdfind /usr/local/bin/fd

RUN mkdir -p /app /logs/verifier
# === END realm base ===
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/task-python \
 && /opt/task-python/bin/pip install --no-cache-dir numpy==2.2.6 scipy==1.15.3
ENV PATH="/opt/task-python/bin:$PATH" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
RUN useradd --create-home --uid 10001 taskagent && install -d -o taskagent -g taskagent -m 755 /app/output
COPY data/ /app/data/
WORKDIR /app
USER taskagent

# === BEGIN local-run shim (Daytona pre-screen only; the pipeline strips this block when packaging) ===
# local-run shim: Harbor on Daytona needs a root default user; the agent still runs as taskagent
USER root
# local-run shim: keep the image environment for the agent user when Harbor switches user with su
RUN printenv | grep -E '^(PATH|LANG|LC_ALL|OPENBLAS_NUM_THREADS|OMP_NUM_THREADS|MKL_NUM_THREADS|PYTHONDONTWRITEBYTECODE|PYTHONUNBUFFERED)=' > /etc/environment \
 && sed -i "s|^ENV_PATH.*|ENV_PATH\tPATH=$PATH|; s|^ENV_SUPATH.*|ENV_SUPATH\tPATH=$PATH|" /etc/login.defs
# === END local-run shim ===
