FROM python:3.12-slim
RUN pip install --no-cache-dir "aiohttp>=3.9,<4"
WORKDIR /opt/blindcontrol
COPY server/ server/
COPY config/ config/
ENV PYTHONPATH=/opt/blindcontrol/server PYTHONUNBUFFERED=1 BC_DATA=/data TZ=Europe/Vienna
VOLUME /data
EXPOSE 80 8080
CMD ["python3", "-m", "blindcontrol"]
