# The replica image: the rule language, the spec interpreter and the difftest collector.
# Nothing else from MIRROR (no storage, discovery or providers) and nothing from targets/.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
# Pinned to the versions the test suite runs against (uv.lock).
RUN pip install --no-cache-dir \
        fastapi==0.167.0 uvicorn==0.56.0 httpx==0.29.0 pydantic==2.14.4 \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin replica

WORKDIR /app
COPY backend/mirror/__init__.py backend/mirror/errors.py backend/mirror/jsonutil.py mirror/
COPY backend/mirror/rules mirror/rules
COPY backend/mirror/replica/__init__.py backend/mirror/replica/app.py mirror/replica/
COPY backend/mirror/difftest/__init__.py backend/mirror/difftest/collect.py mirror/difftest/

USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "mirror.replica.app:app", "--host", "0.0.0.0", "--port", "8000"]
