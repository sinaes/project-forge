FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY app ./app
COPY prompts ./prompts
COPY streamlit_app.py ./
RUN pip install --no-cache-dir .

COPY alembic.ini ./
COPY migrations ./migrations

RUN mkdir -p /app/data /app/artifacts /app/storage \
    && addgroup --system forge \
    && adduser --system --ingroup forge forge \
    && chown -R forge:forge /app

USER forge

EXPOSE 8000 8501

CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
