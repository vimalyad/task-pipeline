# Verifier image. Build context is the tests/ directory.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY task-drop.c /src/task-drop.c
RUN gcc -O2 -Wall -Werror -o /src/task-drop /src/task-drop.c

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1

# Everything assessor.py and a candidate's solve.py may import.
RUN pip install --no-cache-dir numpy==2.2.6 scipy==1.15.3 pytest==8.3.5

# Graded programs run as this account (see task-drop.c and verify.py).
RUN useradd --system --no-create-home --shell /usr/sbin/nologin candidate
COPY --from=build /src/task-drop /usr/local/libexec/task-drop
RUN chown root:root /usr/local/libexec/task-drop && chmod 4755 /usr/local/libexec/task-drop

# Read-only verifier files. The private cases are closed to the candidate account:
# its group is refused, every other user may read.
WORKDIR /tests
COPY test.sh test_outputs.py verify.py assessor.py ./
COPY private/ ./private/
RUN chmod -R a-w,a+rX /tests && chmod a+x /tests/test.sh \
 && chgrp -R candidate /tests/private && chmod -R g-rwx /tests/private \
 && mkdir -p /app/output /logs/verifier

CMD ["/tests/test.sh"]
