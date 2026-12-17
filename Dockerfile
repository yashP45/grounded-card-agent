# API image: FastAPI + the agent. The embedding model is downloaded on first start into
# /app/.cache (a volume), so rebuilds don't fetch it again.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY src ./src
COPY prompts ./prompts
COPY data ./data

EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000"]
