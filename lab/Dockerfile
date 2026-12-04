FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY lab/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt
COPY lab /app/lab
RUN useradd --system --uid 10001 lab
USER lab
# Each service runs from this one image with a different command (see compose.lab.yaml).
CMD ["uvicorn", "lab.gateway.app:app", "--host", "0.0.0.0", "--port", "8080"]
