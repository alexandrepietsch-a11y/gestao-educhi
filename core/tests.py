from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import services
from .models import Cliente, CuentaCobrar, Movimiento, Producto, Proveedor, Usuario, Variante, Vendedor, Venta, sin_iva
from .services import ErrorNegocio


class Base(TestCase):
    def setUp(self):
        self.milton = Usuario.objects.create_user("milton", password="clave123", first_name="Milton", perfil=Usuario.ADMIN)
        self.rosa = Usuario.objects.create_user("rosa", password="clave123", first_name="Rosa", perfil=Usuario.RESTRINGIDO)
        self.cliente = Cliente.objects.create(nombre="La Estrella")
        self.proveedor = Proveedor.objects.create(nombre="Guaraní")
        prod = Producto.objects.create(nombre="Detergente", ubicacion="A-1")
        self.det = Variante.objects.create(
            producto=prod, nombre="5 litros", codigo="DET-5L", precio=82500, precio_min=74800, precio_max=93500,
            costo=55000, stock=12,
        )
        self.carlos = Vendedor.objects.create(nombre="Carlos", comision_pct=5)

    def item(self, cantidad=2, precio=None):
        return [{"id": self.det.id, "cantidad": cantidad, "precio": precio}]


class VentaTests(Base):
    def test_venta_credito_baja_stock_crea_cuenta_y_comision(self):
        venta = services.crear_venta(self.milton, self.cliente, self.item(2), Venta.CREDITO, vendedor=self.carlos)
        self.det.refresh_from_db()
        self.assertEqual(self.det.stock, 10)
        self.assertEqual(venta.numero, 1)
        self.assertEqual(venta.total, 165000)
        self.assertEqual(venta.subtotal, 150000)
        self.assertEqual(venta.iva, 15000)
        self.assertEqual(venta.comision, 8250)  # 5% del total con IVA
        self.assertEqual(venta.vence, timezone.localdate() + timedelta(days=30))
        cuenta = CuentaCobrar.objects.get(venta=venta)
        self.assertEqual((cuenta.importe, cuenta.vence), (165000, venta.vence))
        self.assertEqual(venta.items.get().ganancia, 150000 - 100000)

    def test_contado_no_crea_cuenta_y_numera_en_secuencia(self):
        services.crear_venta(self.milton, self.cliente, self.item(1), Venta.CONTADO)
        segunda = services.crear_venta(self.milton, self.cliente, self.item(1), Venta.CONTADO)
        self.assertEqual(segunda.numero, 2)
        self.assertFalse(CuentaCobrar.objects.exists())

    def test_precio_minimo_bloquea_tambien_al_administrador(self):
        with self.assertRaises(ErrorNegocio):
            services.crear_venta(self.milton, self.cliente, self.item(1, 74799), Venta.CONTADO)
        self.det.refresh_from_db()
        self.assertEqual(self.det.stock, 12)
        self.assertFalse(Venta.objects.exists())

    def test_por_encima_del_maximo_se_permite(self):
        venta = services.crear_venta(self.milton, self.cliente, self.item(1, 99000), Venta.CONTADO)
        self.assertEqual(venta.total, 99000)

    def test_restringido_no_cambia_precio_ni_vencimiento(self):
        lejos = timezone.localdate() + timedelta(days=90)
        venta = services.crear_venta(self.rosa, self.cliente, self.item(1, 99000), Venta.CREDITO, vence=lejos)
        self.assertEqual(venta.total, 82500)
        self.assertEqual(venta.vence, timezone.localdate() + timedelta(days=30))

    def test_sin_stock_no_vende(self):
        with self.assertRaises(ErrorNegocio):
            services.crear_venta(self.milton, self.cliente, self.item(13), Venta.CONTADO)
        # Dos líneas del mismo producto se suman antes de comparar con el stock.
        with self.assertRaises(ErrorNegocio):
            services.crear_venta(self.milton, self.cliente, self.item(7) + self.item(7), Venta.CONTADO)

    def test_anular_devuelve_stock_y_borra_cuenta(self):
        venta = services.crear_venta(self.milton, self.cliente, self.item(2), Venta.CREDITO)
        services.anular_venta(venta, self.milton, "Error de carga")
        self.det.refresh_from_db()
        self.assertEqual(self.det.stock, 12)
        self.assertFalse(CuentaCobrar.objects.exists())
        self.assertTrue(Venta.objects.get(pk=venta.pk).anulada)
        with self.assertRaises(ErrorNegocio):
            services.anular_venta(venta, self.milton, "otra vez")

    def test_no_se_anula_una_venta_ya_cobrada(self):
        venta = services.crear_venta(self.milton, self.cliente, self.item(2), Venta.CREDITO)
        services.cobrar(venta.cuenta, self.milton, timezone.localdate())
        with self.assertRaises(ErrorNegocio):
            services.anular_venta(venta, self.milton, "Error")

    def test_sin_iva_redondea_al_guarani(self):
        self.assertEqual(sin_iva(379500), 345000)
        self.assertEqual(sin_iva(10000), 9091)


class StockTests(Base):
    def test_entrada_restringida_guarda_solo_cantidad(self):
        mov = services.registrar_entrada(self.rosa, self.det, 24, proveedor=self.proveedor, costo=1)
        self.det.refresh_from_db()
        self.assertEqual(self.det.stock, 36)
        self.assertIsNone(mov.costo)
        self.assertEqual(self.det.costo, 55000)
        services.cargar_costo(mov, 60500)
        self.det.refresh_from_db()
        self.assertEqual(self.det.costo, 60500)

    def test_costo_viejo_no_pisa_el_de_la_ultima_compra(self):
        vieja = services.registrar_entrada(self.rosa, self.det, 5)
        services.registrar_entrada(self.milton, self.det, 5, costo=66000)
        services.cargar_costo(vieja, 50000)
        self.det.refresh_from_db()
        self.assertEqual(self.det.costo, 66000)

    def test_material_incluido_baja_stock_sin_cobro(self):
        services.salida_material(self.rosa, self.cliente, self.item(4))
        self.det.refresh_from_db()
        self.assertEqual(self.det.stock, 8)
        self.assertFalse(Venta.objects.exists())
        self.assertFalse(CuentaCobrar.objects.exists())
        mov = Movimiento.objects.get(tipo=Movimiento.MATERIAL)
        self.assertEqual((mov.cliente, mov.cantidad), (self.cliente, -4))
        with self.assertRaises(ErrorNegocio):
            services.salida_material(self.rosa, self.cliente, self.item(9))

    def test_ajuste_exige_motivo(self):
        with self.assertRaises(ErrorNegocio):
            services.ajustar_stock(self.milton, self.det, 10, " ")
        services.ajustar_stock(self.milton, self.det, 10, "Conteo")
        self.det.refresh_from_db()
        self.assertEqual(self.det.stock, 10)


class PantallasTests(Base):
    SOLO_COMPLETO = ["proveedores", "cobrar", "entradas_sin_costo", "producto_nuevo", "vendedores"]
    TODOS = ["inicio", "venta_nueva", "ventas", "entrada", "material", "productos", "clientes", "cliente_nuevo"]

    def test_sin_entrar_manda_al_login(self):
        respuesta = self.client.get(reverse("inicio"))
        self.assertRedirects(respuesta, reverse("entrar") + "?next=/")

    def test_perfil_completo_abre_todas_las_pantallas(self):
        self.client.force_login(self.milton)
        services.crear_venta(self.milton, self.cliente, self.item(1), Venta.CREDITO, vendedor=self.carlos)
        services.registrar_entrada(self.rosa, self.det, 3)
        urls = [reverse(n) for n in self.TODOS + self.SOLO_COMPLETO + ["usuarios", "usuario_nuevo"]]
        urls += [reverse("cobrar") + f"?ver={v}" for v in ("vencidas", "cobradas", "clientes")]
        urls += [reverse(n, args=[1]) for n in ("pedido", "venta_anular", "cobrar_cuenta")]
        urls += [reverse(n, args=[self.det.pk]) for n in ("variante", "variante_editar", "variante_ajustar")]
        urls += [reverse(n, args=[self.det.producto_id]) for n in ("producto", "producto_editar", "variante_nueva")]
        urls += [reverse("cliente", args=[self.cliente.pk]), reverse("proveedor", args=[self.proveedor.pk]),
                 reverse("usuario_editar", args=[self.rosa.pk]), reverse("vendedor_editar", args=[self.carlos.pk])]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_perfil_restringido_no_entra_a_lo_reservado(self):
        self.client.force_login(self.rosa)
        for nombre in self.TODOS:
            with self.subTest(nombre=nombre):
                self.assertEqual(self.client.get(reverse(nombre)).status_code, 200)
        reservadas = [reverse(n) for n in self.SOLO_COMPLETO + ["usuarios"]]
        reservadas += [reverse("variante_editar", args=[self.det.pk]), reverse("cliente", args=[self.cliente.pk])]
        for url in reservadas:
            with self.subTest(url=url):
                self.assertRedirects(self.client.get(url), reverse("inicio"))

    def test_perfil_restringido_nunca_ve_el_costo(self):
        self.client.force_login(self.rosa)
        venta = services.crear_venta(self.rosa, self.cliente, self.item(1), Venta.CONTADO)
        paginas = [reverse("productos"), reverse("variante", args=[self.det.pk]), reverse("venta_nueva"),
                   reverse("entrada"), reverse("material"), reverse("pedido", args=[venta.pk])]
        for url in paginas:
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                self.assertNotIn("55000", html)
                self.assertNotIn("55.000", html)
                self.assertNotIn("Ganancia", html)

    def test_venta_por_la_pantalla(self):
        self.client.force_login(self.milton)
        respuesta = self.client.post(reverse("venta_nueva"), {
            "cliente": self.cliente.pk, "forma_pago": "credito", "vendedor": self.carlos.pk,
            "vence": (timezone.localdate() + timedelta(days=45)).isoformat(),
            "items": '[{"id": %d, "cantidad": 2, "precio": 80000}]' % self.det.pk,
        })
        venta = Venta.objects.get()
        self.assertRedirects(respuesta, reverse("pedido", args=[venta.pk]) + "?nueva=1")
        self.assertEqual(venta.total, 160000)
        self.assertEqual(venta.vence, timezone.localdate() + timedelta(days=45))
        self.assertContains(self.client.get(reverse("pedido", args=[venta.pk])), "COPIA: OFICINA")

    def test_venta_bajo_el_minimo_muestra_el_error(self):
        self.client.force_login(self.milton)
        respuesta = self.client.post(reverse("venta_nueva"), {
            "cliente": self.cliente.pk, "forma_pago": "contado",
            "items": '[{"id": %d, "cantidad": 1, "precio": 100}]' % self.det.pk,
        })
        self.assertContains(respuesta, "No se puede vender")
        self.assertFalse(Venta.objects.exists())

    def test_producto_nuevo_con_stock_inicial(self):
        self.client.force_login(self.milton)
        respuesta = self.client.post(reverse("producto_nuevo"), {
            "p-nombre": "Lavandina", "p-ubicacion": "A-2", "v-nombre": "1 litro", "v-codigo": "lav-1l",
            "v-precio": "9.900", "v-precio_min": "8.800", "v-precio_max": "11.000", "v-costo": "", "v-stock_inicial": "60",
        })
        v = Variante.objects.get(codigo="LAV-1L")
        self.assertRedirects(respuesta, reverse("producto", args=[v.producto_id]))
        self.assertEqual((v.precio, v.stock, v.costo), (9900, 60, None))

    def test_administrador_crea_usuario_y_entra(self):
        self.client.force_login(self.milton)
        self.client.post(reverse("usuario_nuevo"), {
            "first_name": "Ana", "username": "ana", "perfil": "completo", "is_active": "on", "clave": "secreta1",
        })
        self.client.logout()
        self.assertTrue(self.client.login(username="ana", password="secreta1"))
