FROM node:22-slim AS web
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt "psycopg[binary]"
COPY backend backend
COPY --from=web /app/frontend/dist frontend/dist
# The Groww SDK writes its short-lived feed token into its own folder, so that folder must belong to the app's user.
RUN useradd --system --create-home marketlab && mkdir -p /data && chown -R marketlab /data \
    && chown -R marketlab "$(python -c 'import growwapi, os; print(os.path.dirname(growwapi.__file__))')"
USER marketlab
ENV PYTHONPATH=backend PYTHONUNBUFFERED=1 MARKETLAB_DATA_DIR=/data MARKETLAB_HOST=0.0.0.0
VOLUME /data
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8000/api/health', headers={'Host': 'localhost'}), timeout=4)"
CMD ["python", "-m", "marketlab.main"]
