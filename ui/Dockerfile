FROM python:3.13-slim

WORKDIR /app
RUN pip install --no-cache-dir "fastapi>=0.115,<1" "uvicorn>=0.30,<1"

COPY ui/app.py ./app.py
COPY ui/test_app.py ./test_app.py
COPY village_time.py ./village_time.py
COPY map_config.py ./map_config.py
COPY ui/static ./static

ENV VV_RUNTIME_DIR=/data
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
