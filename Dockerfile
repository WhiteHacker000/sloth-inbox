FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --system sloth \
    && useradd --system --gid sloth --create-home sloth \
    && mkdir -p /app/data \
    && chown sloth:sloth /app/data

COPY --chown=sloth:sloth app.py api.py main.py ./
COPY --chown=sloth:sloth backend/ ./backend/
COPY --chown=sloth:sloth .streamlit/config.toml ./.streamlit/config.toml
COPY --chown=sloth:sloth .streamlit/dashboard.css ./.streamlit/dashboard.css

USER sloth

EXPOSE 8501

ENTRYPOINT ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
