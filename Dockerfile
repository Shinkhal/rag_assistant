FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend backend
COPY web web
COPY start.sh .

# Normalize Windows line endings so Bash can run the script.
RUN sed -i 's/\r$//' /app/start.sh \
    && chmod +x /app/start.sh \
    && useradd --create-home appuser

USER appuser

ENV API_HOST=0.0.0.0 \
    PORT=8000

EXPOSE 8000

CMD ["/bin/bash", "/app/start.sh"]
