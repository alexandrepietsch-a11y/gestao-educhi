"""Pasos que usa deploy/ligar-copia.sh. Los secretos entran por la entrada estándar, nunca como argumentos."""
import base64
import configparser
import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core import externo, respaldo

ALCANCE = "https://www.googleapis.com/auth/drive.file"  # rclone solo ve los archivos que él mismo crea
VUELTA = "http://127.0.0.1:53682/"


def _config():
    datos = configparser.ConfigParser(interpolation=None)
    datos.read(os.environ["RCLONE_CONFIG"])
    return datos


def _guardar(datos):
    archivo = Path(os.environ["RCLONE_CONFIG"])
    nuevo = archivo.with_suffix(".tmp")
    nuevo.unlink(missing_ok=True)
    with os.fdopen(os.open(nuevo, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as salida:
        datos.write(salida)
    nuevo.replace(archivo)


class Command(BaseCommand):
    help = "Autoriza Google Drive y prueba la restauración de la copia externa."

    def add_arguments(self, parser):
        parser.add_argument("paso", choices=["estado", "cliente", "enlace", "autorizar", "probar"])

    def handle(self, *args, **options):
        getattr(self, options["paso"])()

    def estado(self):
        """sin-cliente, sin-permiso o listo."""
        drive = _config()["drive"] if _config().has_section("drive") else {}
        self.stdout.write("sin-cliente" if not drive.get("client_secret") else "listo" if drive.get("token") else "sin-permiso")

    def cliente(self):
        texto = sys.stdin.read()
        ident = re.search(r"\d+-\w+\.apps\.googleusercontent\.com", texto)
        secreto = re.search(r"GOCSPX-[\w-]+", texto)
        if not ident or not secreto:
            raise CommandError(f"ID reconhecido: {'sim' if ident else 'NÃO'}; chave secreta reconhecida: {'sim' if secreto else 'NÃO'}.")
        datos = configparser.ConfigParser(interpolation=None)
        datos["drive"] = {"type": "drive", "client_id": ident[0], "client_secret": secreto[0], "scope": "drive.file"}
        _guardar(datos)

    def enlace(self):
        """Primera línea: verificador y estado (para el paso siguiente). Segunda: la dirección que se abre."""
        verificador, estado = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
        reto = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
        consulta = urllib.parse.urlencode({
            "client_id": _config()["drive"]["client_id"], "redirect_uri": VUELTA, "response_type": "code", "scope": ALCANCE,
            "access_type": "offline", "prompt": "consent", "state": estado, "code_challenge": reto, "code_challenge_method": "S256"})
        self.stdout.write(f"{verificador} {estado}\nhttps://accounts.google.com/o/oauth2/v2/auth?{consulta}")

    def autorizar(self):
        verificador, estado = sys.stdin.readline().split()
        consulta = urllib.parse.parse_qs(urllib.parse.urlparse(sys.stdin.readline().strip()).query)
        if consulta.get("state") != [estado] or not consulta.get("code"):
            raise CommandError("O endereço colado não é o desta autorização.")
        datos = _config()
        drive = datos["drive"]
        cuerpo = urllib.parse.urlencode({
            "client_id": drive["client_id"], "client_secret": drive["client_secret"], "code": consulta["code"][0],
            "code_verifier": verificador, "grant_type": "authorization_code", "redirect_uri": VUELTA}).encode()
        try:
            with urllib.request.urlopen("https://oauth2.googleapis.com/token", cuerpo, timeout=30) as r:
                respuesta = json.load(r)
        except urllib.error.HTTPError as error:
            detalle = json.loads(error.read() or b"{}").get("error", error.code)
            raise CommandError(f"O Google recusou a autorização ({detalle}).")
        if not respuesta.get("refresh_token") or ALCANCE not in respuesta.get("scope", "").split():
            raise CommandError("O Google não deu a permissão completa para guardar arquivos no Drive.")
        vence = datetime.now(timezone.utc) + timedelta(seconds=respuesta["expires_in"])
        drive["token"] = json.dumps({"access_token": respuesta["access_token"], "token_type": "Bearer",
                                     "refresh_token": respuesta["refresh_token"], "expiry": vence.isoformat()})
        _guardar(datos)
        if respuesta.get("refresh_token_expires_in"):
            self.stdout.write(f"ATENÇÃO: esta autorização vence em {respuesta['refresh_token_expires_in'] // 86400} dias.")

    def probar(self):
        """Baja la última copia de afuera, la abre con la clave privada y la compara con la local."""
        clave = sys.stdin.read()
        base = os.environ["EDUCHI_EXTERNO_DESTINO"].rstrip("/") + "/diarias"
        nombres = sorted(n for n in externo._correr("rclone", "lsf", base).split() if n.endswith(".age"))
        if not nombres:
            raise CommandError("Não há cópia no destino externo.")
        with tempfile.TemporaryDirectory() as tmp:
            cifrada, abierta, cruda = (Path(tmp) / n for n in ("c.age", "c.gz", "c.sqlite3"))
            externo._correr("rclone", "copyto", f"{base}/{nombres[-1]}", str(cifrada))
            r = subprocess.run(["age", "-d", "-i", "-", "-o", str(abierta), str(cifrada)], input=clave, capture_output=True, text=True)
            if r.returncode:
                raise CommandError("A chave não abriu a cópia.")
            local = respaldo.carpeta() / nombres[-1].removesuffix(".age")
            if local.exists() and local.read_bytes() != abierta.read_bytes():
                raise CommandError("A cópia baixada é diferente da que está na VPS.")
            with gzip.open(abierta, "rb") as entrada, open(cruda, "wb") as salida:
                shutil.copyfileobj(entrada, salida)
            base_abierta = sqlite3.connect(cruda)
            try:
                estado = base_abierta.execute("PRAGMA integrity_check").fetchone()[0]
                tablas = base_abierta.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
                usuarios = base_abierta.execute("SELECT count(*) FROM core_usuario").fetchone()[0]
            finally:
                base_abierta.close()
        if estado != "ok":
            raise CommandError(f"O banco restaurado não passou na verificação: {estado}")
        self.stdout.write(f"RESTAURAÇÃO OK: {nombres[-1]}, íntegra, {tablas} tabelas, {usuarios} usuário(s).")
