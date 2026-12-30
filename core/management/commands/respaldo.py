import os
import time

from django.core.management.base import BaseCommand

from core import externo, respaldo


class Command(BaseCommand):
    help = "Hace una copia de seguridad de la base. Con --cada-horas queda repitiéndola."

    def add_arguments(self, parser):
        parser.add_argument("--cada-horas", type=float, default=0, help="Repetir cada tantas horas (0 = una sola vez).")

    def handle(self, *args, **options):
        dias = int(os.environ.get("EDUCHI_RESPALDOS_DIAS", "30"))
        while True:
            try:
                archivo, borradas = respaldo.respaldar(dias)
                tamano = archivo.stat().st_size // 1024
                self.stdout.write(f"Copia guardada: {archivo.name} ({tamano} KB). Copias viejas borradas: {borradas}.")
                if externo.activo():
                    externo.enviar(archivo)
                    self.stdout.write("Copia externa cifrada y enviada.")
            except Exception as error:  # el ciclo sigue: una falla no debe apagar las copias siguientes
                self.stderr.write(f"ERROR al hacer la copia: {error}")
                if not options["cada_horas"]:
                    raise
            if not options["cada_horas"]:
                return
            time.sleep(options["cada_horas"] * 3600)
