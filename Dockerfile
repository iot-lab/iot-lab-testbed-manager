FROM python:3.12-slim AS builder

WORKDIR /build
COPY pyproject.toml .
# dependencies of pyproject.toml, the single list
RUN python -c "import tomllib; print('\\n'.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))" \
        > requirements.txt && \
    pip install --no-cache-dir --target /deps -r requirements.txt


FROM python:3.12-slim

# Non-root user
RUN useradd --system --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder /deps /usr/local/lib/python3.12/site-packages/
COPY app/ ./app/
# AGPL: the license goes with every copy of the image
COPY LICENSE NOTICE ./

USER appuser

# Proxies trusted for X-Forwarded-For and X-Forwarded-Proto, read by
# uvicorn itself: set it to the address of the reverse proxy. A client
# address taken from an untrusted header would defeat the login rate limit.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FORWARDED_ALLOW_IPS=127.0.0.1

EXPOSE 8081

CMD ["python", "-m", "uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8081", \
     "--workers", "4", \
     "--proxy-headers"]
