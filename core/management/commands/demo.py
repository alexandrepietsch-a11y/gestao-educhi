from django.core.management.base import BaseCommand, CommandError

from core import services
from datetime import timedelta

from django.utils import timezone

from core.models import Cliente, Contrato, CuentaPagar, Producto, Proveedor, Usuario, Variante, Vehiculo, Vendedor


class Command(BaseCommand):
    help = "Carga datos ficticios para probar el sistema. Solo funciona con la base vacía."

    def handle(self, *args, **options):
        if Usuario.objects.exists() or Producto.objects.exists():
            raise CommandError("La base ya tiene datos. Los datos de prueba solo se cargan en una base vacía.")
        milton = Usuario.objects.create_user("milton", password="educhi123", first_name="Milton", perfil=Usuario.ADMIN)
        rosa = Usuario.objects.create_user("rosa", password="educhi123", first_name="Rosa", perfil=Usuario.RESTRINGIDO)
        Vendedor.objects.create(nombre="Carlos", comision_pct=5)
        Vendedor.objects.create(nombre="Rosa", comision_pct=5, usuario=rosa)
        for nombre, tel, direccion in [
            ("Supermercado La Estrella", "(021) 555 0134", "Av. Mariscal López 1234, Asunción"),
            ("Colegio San Roque", "(021) 555 0178", "Calle Palma 456, Asunción"),
            ("Clínica Santa Lucía", "(021) 555 0112", "Av. España 890, Asunción"),
        ]:
            Cliente.objects.create(nombre=nombre, telefono=tel, direccion=direccion)
        for nombre in ["Distribuidora Guaraní", "Química del Este", "Papelera Central"]:
            Proveedor.objects.create(nombre=nombre)
        productos = [
            ("Detergente neutro", "A-1", [("1 litro", "DET-1L", 13200, 19800, 17600, 22000, 48),
                                          ("5 litros", "DET-5L", 55000, 82500, 74800, 93500, 12)]),
            ("Lavandina", "A-2", [("1 litro", "LAV-1L", 6600, 9900, 8800, 11000, 60),
                                  ("5 litros", "LAV-5L", 27500, 41800, 38500, 46200, 0)]),
            ("Desinfectante lavanda", "A-3", [("1 litro", "DES-LAV-1L", 11000, 16500, 14300, 18700, 25)]),
            ("Papel higiénico", "B-1", [("Paquete x30", "PAP-HIG-30", None, 71500, 66000, 79200, 18)]),
            ("Bolsa de residuos 100 L", "B-2", [("Paquete x10", "BOL-100L", 8800, 13200, 12100, 15400, 140)]),
            ("Escoba plástica", "C-1", [("", "ESC-01", 16500, 27500, 24200, 33000, 9)]),
        ]
        for nombre, lugar, variantes in productos:
            prod = Producto.objects.create(nombre=nombre, ubicacion=lugar)
            for pres, codigo, costo, precio, minimo, maximo, stock in variantes:
                v = Variante.objects.create(producto=prod, nombre=pres, codigo=codigo, costo=costo, precio=precio,
                                            precio_min=minimo, precio_max=maximo)
                if stock:
                    services.ajustar_stock(milton, v, stock, "Stock inicial")
        hoy = timezone.localdate()
        mes_pasado = (hoy.replace(day=1) - timedelta(days=1)).replace(day=1)
        for nombre, servicio, valor, dia in [
            ("Colegio San Roque", "Limpieza diaria del colegio", 1000000, 10),
            ("Clínica Santa Lucía", "Limpieza y desinfección", 1800000, 5),
        ]:
            Contrato.objects.create(cliente=Cliente.objects.get(nombre=nombre), descripcion=servicio, valor=valor,
                                    dia_vencimiento=dia, inicio=mes_pasado)
        services.generar_mensualidades()
        camioneta = Vehiculo.objects.create(nombre="Camioneta Hilux", chapa="ABC 123")
        for dias, km, litros, importe in [(21, 48200, 55, 420000), (12, 48750, 52, 400000), (3, 49310, 54, 415000)]:
            CuentaPagar.objects.create(
                categoria="combustible", descripcion="Diésel", importe=importe, fecha=hoy - timedelta(days=dias),
                vence=hoy - timedelta(days=dias), pagada_el=hoy - timedelta(days=dias), pagada_por=milton,
                vehiculo=camioneta, usuario=milton, km=km, litros=litros,
            )
        CuentaPagar.objects.create(categoria="aceite", descripcion="Aceite y filtro", importe=380000,
                                   fecha=hoy - timedelta(days=8), vence=hoy, vehiculo=camioneta, usuario=milton, km=49000)
        CuentaPagar.objects.create(categoria="alquiler", descripcion="Depósito", importe=2500000, fecha=hoy,
                                   vence=hoy + timedelta(days=5), usuario=milton)
        CuentaPagar.objects.create(categoria="mercaderia", descripcion="Factura 001-123", importe=1320000,
                                   fecha=hoy - timedelta(days=20), vence=hoy - timedelta(days=3),
                                   proveedor=Proveedor.objects.first(), usuario=milton)
        self.stdout.write("Datos de prueba cargados. Usuarios: milton y rosa, contraseña educhi123.")
