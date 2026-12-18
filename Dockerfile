# Single-service production/demo image (FastAPI + built React SPA)
FROM node:22-alpine AS frontend-build
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY backend/pyproject.toml ./
RUN pip install --no-cache-dir .

COPY backend/app ./app
COPY --from=frontend-build /frontend/dist /app/static

ENV OPSPILOT_ENV=production \
    OPSPILOT_LLM_MODE=mock \
    OPSPILOT_SEED_DEMO=true \
    PORT=8000

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
