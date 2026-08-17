FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN addgroup --system compassly && adduser --system --ingroup compassly compassly

COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir ".[browser]" \
    && python -m playwright install --with-deps chromium

RUN mkdir -p /app/data && chown -R compassly:compassly /app
USER compassly

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
