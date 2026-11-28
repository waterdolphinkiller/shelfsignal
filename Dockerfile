FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml requirements.txt README.md ./
COPY shelfsignal ./shelfsignal
COPY fixtures ./fixtures

RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps .

EXPOSE 8000
CMD ["shelfsignal", "serve", "--host", "0.0.0.0", "--port", "8000", "--db", "/data/shelfsignal.db"]
