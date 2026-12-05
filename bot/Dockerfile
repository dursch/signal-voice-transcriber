FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py store.py dashboard.py translation.py demo.py ./
COPY templates ./templates
EXPOSE 8080
CMD ["python", "app.py"]
