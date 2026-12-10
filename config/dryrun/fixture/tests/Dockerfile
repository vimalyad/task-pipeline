FROM python:3.12-slim-bookworm AS runtime
FROM python:3.12-slim-bookworm
COPY --from=runtime / /runner/
COPY private/ /verify/private/
COPY verify.py assessor.py test.sh /verify/
RUN chmod 700 /verify && mkdir -p /app/output /logs/verifier /runner/app && chmod 755 /runner/app


RUN pip install --no-cache-dir pytest==8.3.5
COPY test_outputs.py /tests/test_outputs.py
COPY test.sh /tests/test.sh
CMD ["sh","/tests/test.sh"]
