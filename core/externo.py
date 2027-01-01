"""Copia externa: cifra la copia diaria (age) y la manda fuera del servidor (rclone).

El servidor conoce solamente la clave pública (EDUCHI_AGE_PUBLICA). Nunca genera, pide, guarda ni recibe
la clave privada. Descifrar y comprobar la restauración se hace fuera (ferramentas/verificar_copia.py).

Cada envío usa un nombre nuevo y no borra nada afuera, salvo que EDUCHI_EXTERNO_APAGAR sea exactamente "1".
El recibo sirve para comprobar integridad. No demuestra quién creó la copia.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from django.utils import timezone

from . import respaldo

DIAS, MESES = 30, 12
MAXIMO_SIN_COPIA = timedelta(hours=48)
SUFIJO = ".sqlite3.gz"
# Destinatario X25519 de age: "age1" y 58 caracteres bech32.
PUBLICA = re.compile(r"age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}")


def activo():
    return bool(os.environ.get("EDUCHI_AGE_PUBLICA") and os.environ.get("EDUCHI_EXTERNO_DESTINO"))


def publica():
    """La clave pública configurada. Si no lo es, falla sin repetir el valor (podría ser un secreto)."""
    valor = os.environ.get("EDUCHI_AGE_PUBLICA", "").strip()
    if not PUBLICA.fullmatch(valor):
        raise RuntimeError("EDUCHI_AGE_PUBLICA no es una clave pública age válida.")
    return valor


def _estado_archivo():
    return respaldo.carpeta() / "externo.json"


def _leer():
    try:
        return json.loads(_estado_archivo().read_text())
    except (OSError, ValueError):
        return {}


def _guardar(datos):
    nuevo = _estado_archivo().with_suffix(".tmp")
    nuevo.write_text(json.dumps(datos))
    nuevo.replace(_estado_archivo())


def _correr(*orden):
    r = subprocess.run(orden, capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise RuntimeError(f"{orden[0]} falló: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def cifrar(archivo, destino):
    _correr("age", "-r", publica(), "-o", str(destino), str(archivo))


def _huella(archivo, algoritmo="sha256"):
    h = hashlib.new(algoritmo)
    with open(archivo, "rb") as entrada:
        for trozo in iter(lambda: entrada.read(1 << 20), b""):
            h.update(trozo)
    return h.hexdigest()


def _subir(local, remoto):
    """Sube sin modificar lo que ya exista (--immutable) y compara con lo que quedó en el destino."""
    _correr("rclone", "copyto", "--immutable", str(local), remoto)
    leido = _correr("rclone", "md5sum", remoto).split()
    if not leido or leido[0] != _huella(local, "md5"):
        raise RuntimeError("La copia enviada no coincide con la original.")


def enviar(archivo):
    """Cifra, manda y comprueba. Por defecto no borra ni reemplaza ninguna copia de afuera."""
    base = os.environ["EDUCHI_EXTERNO_DESTINO"].rstrip("/")
    datos = _leer()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cifrada = Path(tmp) / "copia.age"
            cifrar(archivo, cifrada)
            huella = _huella(cifrada)
            # age cifra distinto cada vez, así que la huella hace que el nombre no se repita.
            nombre = f"{archivo.name.removesuffix(SUFIJO)}-{huella[:12]}{SUFIJO}.age"
            _subir(cifrada, f"{base}/diarias/{nombre}")

            mes = f"{respaldo.PREFIJO}{timezone.localdate():%Y-%m}"
            _correr("rclone", "mkdir", f"{base}/mensuales")
            mensual = None
            if not any(n.startswith(mes) for n in _correr("rclone", "lsf", f"{base}/mensuales").split()):
                mensual = f"{mes}-{huella[:12]}{SUFIJO}.age"
                _subir(cifrada, f"{base}/mensuales/{mensual}")

            recibo = {
                "formato": 1,
                "alcance": "integridad; no autentica el origen",
                "archivo": nombre,
                "mensual": mensual,
                "bytes": cifrada.stat().st_size,
                "sha256_cifrado": huella,
                "sha256_gzip": _huella(archivo),
                "destinatario": publica(),
                "enviado": timezone.now().isoformat(),
            }
            recibos = respaldo.carpeta() / "recibos"
            recibos.mkdir(exist_ok=True)
            local = recibos / f"{nombre}.json"
            with open(local, "x") as salida:
                salida.write(json.dumps(recibo, indent=1))
            _subir(local, f"{base}/recibos/{local.name}")

        # Retención: apagada por defecto. Encenderla exige un plan y aprobación aparte.
        if os.environ.get("EDUCHI_EXTERNO_APAGAR") == "1":
            for carpeta, dias in (("diarias", DIAS), ("mensuales", MESES * 31)):
                _correr("rclone", "delete", "--min-age", f"{dias}d", "--include", f"{respaldo.PREFIJO}*.age",
                        f"{base}/{carpeta}")
    except Exception as error:
        _guardar({**datos, "error": str(error)[:300]})
        raise
    _guardar({"ultimo": timezone.now().isoformat()})


def situacion():
    """Para la pantalla: None si no está configurada; si no, la última fecha y si hay que avisar."""
    if not activo():
        return None
    datos = _leer()
    ultimo = datetime.fromisoformat(datos["ultimo"]) if datos.get("ultimo") else None
    atrasada = ultimo is not None and timezone.now() - ultimo > MAXIMO_SIN_COPIA
    return {"ultimo": ultimo, "falla": bool(datos.get("error")) or atrasada}
