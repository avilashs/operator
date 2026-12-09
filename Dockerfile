FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pvc_resizer ./pvc_resizer
USER 65532:65532
EXPOSE 8000
ENTRYPOINT ["python", "-m", "pvc_resizer"]
