FROM python:3.11-slim
RUN groupadd --gid 10001 bridge && useradd --uid 10001 --gid 10001 --no-create-home bridge \
    && install -d -m 0700 -o bridge -g bridge /data
WORKDIR /app
COPY bridge.py .
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python", "bridge.py"]
