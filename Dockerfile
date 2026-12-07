FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY static static
ENV DATABASE_PATH=/data/app.db
VOLUME /data
EXPOSE 8000
# One worker process: the background worker thread lives inside it (see README, async design).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
