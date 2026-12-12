FROM python:3.12-slim
RUN pip install --no-cache-dir requests beautifulsoup4 rich
WORKDIR /app
COPY *.py ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "web.py"]
