FROM python:3.12-slim

WORKDIR /app

# 의존성 먼저 설치 (캐시 활용)
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 앱 코드만 복사 (.env, users.yaml은 포함하지 않음)
COPY backend/ ./

# 디렉토리 생성
RUN mkdir -p /app/data /app/data/backups /app/logs

EXPOSE 8000

ENV PYTHONPATH=/app
ENV DATABASE_URL=sqlite:////app/data/hubspot.db

# 헬스체크
HEALTHCHECK --interval=60s --timeout=5s \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/login')" || exit 1

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
