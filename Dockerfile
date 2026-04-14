FROM python:3.11-slim

WORKDIR /app

# Install Python dependencies (requirements.txt = full bot deps; requirements-api.txt = API-only subset)
COPY requirements.txt requirements-api.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY src/ ./src/

# /data is the persistent volume mount point — created here so it exists
# even before the volume is mounted (e.g. during local builds without compose)
RUN mkdir -p /data

# No CMD — overridden per-service in docker-compose.yml
