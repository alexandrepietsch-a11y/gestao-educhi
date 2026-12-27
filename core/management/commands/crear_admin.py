import os

from django.core.management.base import BaseCommand

from core.models import Usuario


class Command(BaseCommand):
    help = "Crea el primer usuario administrador si todavía no hay ningún usuario."

    def handle(self, *args, **options):
        if Usuario.objects.exists():
            self.stdout.write("Ya hay usuarios: no se crea ninguno.")
            return
        usuario = os.environ.get("EDUCHI_ADMIN_USUARIO", "milton")
        clave = os.environ.get("EDUCHI_ADMIN_CLAVE")
        if not clave:
            self.stderr.write("Defina EDUCHI_ADMIN_CLAVE para crear el primer usuario.")
            return
        Usuario.objects.create_user(
            username=usuario, password=clave, first_name=usuario.capitalize(), perfil=Usuario.ADMIN
        )
        self.stdout.write(f"Usuario administrador '{usuario}' creado.")
