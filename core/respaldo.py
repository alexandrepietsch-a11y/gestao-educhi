"""Copias de seguridad de la base de datos (SQLite)."""
import gzip
import os
import shutil
import sqlite3
import tempfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

PREFIJO = "educhi-"


def carpeta():
    destino = Path(os.environ.get("EDUCHI_RESPALDOS_DIR", settings.DATA_DIR / "respaldos"))
    destino.mkdir(parents=True, exist_ok=True)
    return destino


def copia_comprimida(destino):
    """Copia consistente de la base, aunque el sistema esté en uso, comprimida en `destino`."""
    with tempfile.TemporaryDirectory() as tmp:
        cruda = Path(tmp) / "copia.sqlite3"
        origen = sqlite3.connect(settings.DATABASES["default"]["NAME"])
        copia = sqlite3.connect(cruda)
        try:
            origen.backup(copia)
            estado = copia.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            copia.close()
            origen.close()
        if estado != "ok":
            raise RuntimeError(f"La copia no pasó la verificación: {estado}")
        with open(cruda, "rb") as entrada, gzip.open(destino, "wb") as salida:
            shutil.copyfileobj(entrada, salida)
    return destino


def respaldar(dias=30):
    """Crea la copia de hoy y borra las que tienen más de `dias` días. Devuelve (archivo, borradas)."""
    ahora = timezone.localtime()
    archivo = carpeta() / f"{PREFIJO}{ahora:%Y-%m-%d-%H%M}.sqlite3.gz"
    copia_comprimida(archivo)
    limite = (ahora - timedelta(days=dias)).timestamp()
    borradas = 0
    for viejo in carpeta().glob(f"{PREFIJO}*.sqlite3.gz"):
        if viejo != archivo and viejo.stat().st_mtime < limite:
            viejo.unlink()
            borradas += 1
    return archivo, borradas


def ultima():
    copias = sorted(carpeta().glob(f"{PREFIJO}*.sqlite3.gz"), key=lambda p: p.stat().st_mtime)
    return copias[-1] if copias else None
