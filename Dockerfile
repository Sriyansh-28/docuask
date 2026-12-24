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

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The search model, 34 MB. On its own, so that a change in the app doesn't
# download it again.
COPY backend/app/__init__.py backend/app/embed.py ./app/
RUN python -m app.embed

COPY backend/app ./app
COPY --from=frontend /fe/dist ./static

# Not root. Nothing is kept in the container: documents are in Postgres.
RUN useradd --create-home docuask
USER docuask

# Hosts pass the port to listen on as $PORT.
EXPOSE 7860
CMD ["sh", "-c", "exec uvicorn app.server:root --host 0.0.0.0 --port ${PORT:-7860}"]
