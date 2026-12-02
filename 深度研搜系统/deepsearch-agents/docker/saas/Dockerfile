FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
WORKDIR /srv
COPY requirements-saas.txt ./
RUN pip install --no-cache-dir -r requirements-saas.txt && useradd --uid 10001 --create-home research && mkdir /data && chown research:research /data
COPY app/saas ./app/saas
RUN touch app/__init__.py
USER research
ENV SAAS_DATA_DIR=/data
CMD ["uvicorn", "app.saas.api:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
