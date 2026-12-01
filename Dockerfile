FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend backend
COPY frontend frontend
COPY streamlit_app.py .
COPY .streamlit .streamlit
COPY dev.sh .

# Normalize Windows line endings so Bash can run the script.
RUN sed -i 's/\r$//' /app/dev.sh \
    && useradd --create-home appuser

USER appuser

ENV API_HOST=127.0.0.1 \
    API_PORT=8001 \
    UI_HOST=0.0.0.0 \
    API_BASE=http://127.0.0.1:8001

CMD ["/bin/bash", "-c", "export UI_PORT=\"${PORT:-8501}\"; exec /bin/bash /app/dev.sh"]