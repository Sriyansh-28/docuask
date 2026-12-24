# One image, one service, one address. render.yaml deploys it, and
# docker-compose.yml runs the same thing on your machine.

# ---- Stage 1: build the web page ----
FROM node:24-slim AS frontend
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build            # outputs /fe/dist

# ---- Stage 2: the API, which also serves the page ----
FROM python:3.12-slim
WORKDIR /app

# faiss-cpu needs OpenMP when it runs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY --from=frontend /fe/dist ./static

# Not root. /data is for a mounted volume; without one, the usage numbers go to
# /tmp and are lost on a restart.
RUN useradd --create-home docuask && mkdir /data && chown docuask /data
USER docuask
ENV DOCUASK_DB=/tmp/docuask.db

# Hosts pass the port to listen on as $PORT.
EXPOSE 7860
CMD ["sh", "-c", "exec uvicorn app.server:root --host 0.0.0.0 --port ${PORT:-7860}"]
