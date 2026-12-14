FROM python:3.12-slim
RUN pip install --no-cache-dir requests beautifulsoup4 rich git+https://github.com/Juvenal-Yescas/mediafire-dl
WORKDIR /app
COPY *.py ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "web.py"]
