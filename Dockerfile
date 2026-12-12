FROM python:3.12.8-slim-bookworm
RUN pip install --no-cache-dir "psycopg[binary]==3.2.3"
WORKDIR /app
COPY sim /app/sim
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "sim.ingest"]
