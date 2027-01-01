FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 EDUCHI_DATA_DIR=/data
WORKDIR /app

# rclone envía la copia externa
RUN apt-get update && apt-get install -y --no-install-recommends rclone ca-certificates && rm -rf /var/lib/apt/lists/*

# age la cifra. Binario oficial fijado por versión y SHA-256 (el de Debian no conoce las claves poscuánticas).
# Solo se instala "age": este servidor no crea claves. Para cambiar de versión, cambiar juntas las tres líneas.
RUN set -eu; v=v1.4.0; arq=$(dpkg --print-architecture); \
    case "$arq" in \
      amd64) suma=63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd ;; \
      arm64) suma=2d6f8a8c3eb30f365103993601a71fce71e57eeccf6a4c43c42192f899eab436 ;; \
      *) echo "arquitectura sin age fijado: $arq"; exit 1 ;; \
    esac; \
    python -c 'import sys, urllib.request as u; u.urlretrieve(sys.argv[1], "/tmp/age.tar.gz")' \
      "https://github.com/FiloSottile/age/releases/download/$v/age-$v-linux-$arq.tar.gz"; \
    echo "$suma  /tmp/age.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/age.tar.gz -C /usr/local/bin --strip-components=1 --no-same-owner age/age; \
    rm /tmp/age.tar.gz; sha256sum /usr/local/bin/age; age --version

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN EDUCHI_SECRET_KEY=solo-para-construir EDUCHI_DATA_DIR=/tmp/build python manage.py collectstatic --noinput \
    && useradd --create-home educhi && mkdir -p /data /rclone && chown educhi /data /rclone
USER educhi

EXPOSE 8000
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py crear_admin && exec gunicorn educhi.wsgi --bind 0.0.0.0:8000 --workers 2 --access-logfile -"]
