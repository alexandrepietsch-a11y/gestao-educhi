"""Pasos que usa deploy/ligar-copia.sh. Los secretos de Google entran por la entrada estándar.

No hay ningún paso que reciba la clave privada de las copias: la restauración se comprueba fuera del servidor.
"""
import base64
import configparser
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core import externo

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
    help = "Autoriza Google Drive y valida la clave pública de las copias."

    def add_arguments(self, parser):
        parser.add_argument("paso", choices=["estado", "cliente", "enlace", "autorizar", "destinatario"])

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

    def destinatario(self):
        """Valida una clave PÚBLICA (forma y, con age, suma de control) y la devuelve. Si falla, no repite lo recibido."""
        valor = sys.stdin.readline().strip()
        if not externo.PUBLICA.fullmatch(valor):
            raise CommandError("Não é uma chave pública age pós-quântica (age1pq1...). "
                               f"Recebidos {len(valor)} caracteres, esperados {externo.LARGO}. Nada foi gravado.")
        r = subprocess.run(["age", "-r", valor], input=b"", capture_output=True, env={**os.environ, **externo.POLITICA})
        if r.returncode:
            raise CommandError("A chave pública está incompleta ou errada. Nada foi gravado.")
        self.stdout.write(valor)
