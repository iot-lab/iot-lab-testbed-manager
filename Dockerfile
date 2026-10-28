FROM python:3.12-slim AS builder

WORKDIR /build
COPY pyproject.toml .
RUN pip install --no-cache-dir hatchling && \
    pip install --no-cache-dir --target /deps \
        fastapi \
        "uvicorn[standard]" \
        pydantic \
        pydantic-settings \
        ldap3 \
        passlib \
        httpx \
        asyncpg \
        python-multipart \
        aiosmtplib \
        jinja2 \
        orjson


FROM python:3.12-slim

# Non-root user
RUN useradd --system --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder /deps /usr/local/lib/python3.12/site-packages/
COPY app/ ./app/

USER appuser

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8081

CMD ["python", "-m", "uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8081", \
     "--workers", "4", \
     "--proxy-headers", \
     "--forwarded-allow-ips", "*"]
