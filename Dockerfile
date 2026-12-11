FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py make_config.py ./
COPY templates templates
COPY static static
# config.json and quests.db live in the /data volume, not in the image
ENV SIDEQUESTS_CONF=/data/config.json SIDEQUESTS_DB=/data/quests.db
VOLUME /data
EXPOSE 8230
CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:8230", "--access-logfile", "-", "app:app"]
