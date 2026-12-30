FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 EDUCHI_DATA_DIR=/data
WORKDIR /app

# age cifra la copia externa; rclone la envía
RUN apt-get update && apt-get install -y --no-install-recommends age rclone ca-certificates && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN EDUCHI_SECRET_KEY=solo-para-construir EDUCHI_DATA_DIR=/tmp/build python manage.py collectstatic --noinput \
    && useradd --create-home educhi && mkdir -p /data /rclone && chown educhi /data /rclone
USER educhi

EXPOSE 8000
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py crear_admin && exec gunicorn educhi.wsgi --bind 0.0.0.0:8000 --workers 2 --access-logfile -"]
