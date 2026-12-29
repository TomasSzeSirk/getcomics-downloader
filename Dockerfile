FROM python:3.12-slim
RUN pip install --no-cache-dir requests beautifulsoup4 rich
RUN apt-get update && apt-get install -y git
RUN pip install --no-cache-dir git+https://github.com/Juvenal-Yescas/mediafire-dl
WORKDIR /app
COPY *.py htmx.min.js ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "web.py"]
