"""Copia externa: cifra la copia diaria (age) y la manda fuera del servidor (rclone).

La clave pública está en EDUCHI_AGE_PUBLICA. La privada, la única que abre las copias, nunca está en el servidor.
"""
import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from django.utils import timezone

from . import respaldo

DIAS, MESES = 30, 12
MAXIMO_SIN_COPIA = timedelta(hours=48)


def activo():
    return bool(os.environ.get("EDUCHI_AGE_PUBLICA") and os.environ.get("EDUCHI_EXTERNO_DESTINO"))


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
    _correr("age", "-r", os.environ["EDUCHI_AGE_PUBLICA"], "-o", str(destino), str(archivo))


def enviar(archivo):
    """Cifra y manda la copia. Solo borra copias viejas de afuera después de un envío correcto."""
    base = os.environ["EDUCHI_EXTERNO_DESTINO"].rstrip("/")
    datos = _leer()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cifrada = Path(tmp) / f"{archivo.name}.age"
            cifrar(archivo, cifrada)
            _correr("rclone", "copyto", str(cifrada), f"{base}/diarias/{cifrada.name}")
            mes = f"{respaldo.PREFIJO}{timezone.localdate():%Y-%m}.sqlite3.gz.age"
            _correr("rclone", "copyto", "--ignore-existing", str(cifrada), f"{base}/mensuales/{mes}")
        for carpeta, dias in (("diarias", DIAS), ("mensuales", MESES * 31)):
            _correr("rclone", "delete", "--min-age", f"{dias}d", "--include", f"{respaldo.PREFIJO}*.age", f"{base}/{carpeta}")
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
