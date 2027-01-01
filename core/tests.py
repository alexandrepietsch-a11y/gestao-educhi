import contextlib
import gzip
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase, TransactionTestCase
from openpyxl import Workbook
from django.urls import reverse
from django.utils import timezone

from . import externo, importar, respaldo, services
from .models import (
    Cliente, Contrato, CuentaCobrar, CuentaPagar, Movimiento, Producto, Proveedor, Usuario, Variante, Vehiculo,
    Vendedor, Venta, sin_iva,
)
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
    SOLO_COMPLETO = [
        "proveedores", "cobrar", "entradas_sin_costo", "producto_nuevo", "vendedores", "contratos", "contrato_nuevo",
        "reajuste", "pagar", "pagar_nueva", "comisiones", "vehiculos", "vehiculo_nuevo", "informes", "informe_ventas",
        "informe_clientes", "informe_proveedores", "informe_material", "informe_vehiculos", "informe_cuentas",
        "informe_stock", "importar",
    ]
    TODOS = ["inicio", "venta_nueva", "ventas", "entrada", "material", "productos", "clientes", "cliente_nuevo"]

    def test_sin_entrar_manda_al_login(self):
        respuesta = self.client.get(reverse("inicio"))
        self.assertRedirects(respuesta, reverse("entrar") + "?next=/")

    def test_perfil_completo_abre_todas_las_pantallas(self):
        self.client.force_login(self.milton)
        services.crear_venta(self.milton, self.cliente, self.item(1), Venta.CREDITO, vendedor=self.carlos)
        services.registrar_entrada(self.rosa, self.det, 3)
        services.registrar_entrada(self.milton, self.det, 3, proveedor=self.proveedor, costo=56000)
        services.salida_material(self.rosa, self.cliente, self.item(1))
        contrato = Contrato.objects.create(cliente=self.cliente, descripcion="Limpieza", valor=1000000,
                                           inicio=timezone.localdate())
        camion = Vehiculo.objects.create(nombre="Hilux", chapa="ABC 123")
        gasto = CuentaPagar.objects.create(categoria="combustible", importe=200000, vence=timezone.localdate(),
                                           vehiculo=camion, usuario=self.milton, km=1000, litros=30)
        CuentaPagar.objects.create(categoria="combustible", importe=200000, vence=timezone.localdate(),
                                   vehiculo=camion, usuario=self.milton, km=1400, litros=40)
        CuentaPagar.objects.create(categoria="aceite", importe=150000, vence=timezone.localdate(), vehiculo=camion,
                                   usuario=self.milton, km=1200)
        extra = [reverse("contrato", args=[contrato.pk]), reverse("contrato_editar", args=[contrato.pk]),
                 reverse("vehiculo", args=[camion.pk]), reverse("vehiculo_combustible", args=[camion.pk]),
                 reverse("pagar_nueva") + f"?vehiculo={camion.pk}&categoria=aceite", reverse("pagar_cuenta", args=[gasto.pk]),
                 reverse("pagar_editar", args=[gasto.pk]), reverse("comisiones_pagar", args=[self.carlos.pk]),
                 reverse("reajuste") + "?pct=5", reverse("informe_ventas") + "?anio=2025",
                 reverse("pagar") + "?ver=pagadas", reverse("importar_modelo", args=["productos"])]
        urls = extra + [reverse(n) for n in self.TODOS + self.SOLO_COMPLETO + ["usuarios", "usuario_nuevo"]]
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


class ContratoTests(Base):
    def contrato(self, **kw):
        datos = {"cliente": self.cliente, "descripcion": "Limpieza", "valor": 1000000, "dia_vencimiento": 10,
                 "inicio": date(2026, 11, 1)}
        datos.update(kw)
        return Contrato.objects.create(**datos)

    def test_mensualidad_con_iva_vence_el_mes_siguiente_y_no_se_repite(self):
        con = self.contrato()
        self.assertEqual(services.generar_mensualidades(date(2026, 12, 27)), 2)
        self.assertEqual(services.generar_mensualidades(date(2026, 12, 28)), 0)
        nov, dic = con.cuentas.order_by("periodo")
        self.assertEqual((nov.importe, nov.vence, nov.concepto), (1100000, date(2026, 12, 10), "Contrato · noviembre 2026"))
        self.assertEqual(dic.vence, date(2027, 1, 10))
        self.assertEqual(services.generar_mensualidades(date(2027, 1, 1)), 1)

    def test_dia_31_cae_en_el_ultimo_dia_de_febrero(self):
        con = self.contrato(dia_vencimiento=31, inicio=date(2027, 1, 15))
        services.generar_mensualidades(date(2027, 1, 20))
        self.assertEqual(con.cuentas.get().vence, date(2027, 2, 28))

    def test_contrato_terminado_deja_de_generar(self):
        con = self.contrato(inicio=timezone.localdate())
        services.terminar_contrato(con)
        self.assertEqual(con.cuentas.count(), 1)
        self.assertEqual(services.generar_mensualidades(timezone.localdate() + timedelta(days=70)), 0)

    def test_reajuste_general_ajustable_por_contrato(self):
        a, b, c = self.contrato(), self.contrato(valor=500000), self.contrato(valor=333333)
        hoy = date(2027, 7, 1)
        services.reajustar_contratos(self.milton, {a.pk: Decimal("5"), b.pk: Decimal("7.5"), c.pk: Decimal("0")}, hoy)
        valores = [Contrato.objects.get(pk=x.pk).valor for x in (a, b, c)]
        self.assertEqual(valores, [1050000, 537500, 333333])
        # La cuenta de julio ya quedó con el valor anterior; agosto sale con el nuevo.
        self.assertEqual(a.cuentas.get(periodo=date(2027, 7, 1)).importe, 1100000)
        services.generar_mensualidades(date(2027, 8, 1))
        self.assertEqual(a.cuentas.get(periodo=date(2027, 8, 1)).importe, 1155000)
        self.assertEqual(a.reajustes.get().valor_antes, 1000000)

    def test_contratos_no_generan_comision(self):
        self.contrato()
        services.generar_mensualidades()
        self.assertFalse(services.comisiones_pendientes().exists())


class DineroTests(Base):
    def test_comisiones_se_pagan_por_vendedor(self):
        services.crear_venta(self.milton, self.cliente, self.item(2), Venta.CONTADO, vendedor=self.carlos)
        anulada = services.crear_venta(self.milton, self.cliente, self.item(1), Venta.CONTADO, vendedor=self.carlos)
        services.anular_venta(anulada, self.milton, "Error")
        services.crear_venta(self.milton, self.cliente, self.item(1), Venta.CONTADO)  # sin vendedor
        self.assertEqual(sum(v.comision for v in services.comisiones_pendientes(self.carlos)), 8250)
        self.assertEqual(services.pagar_comisiones(self.carlos, timezone.localdate()), 1)
        self.assertFalse(services.comisiones_pendientes().exists())
        with self.assertRaises(ErrorNegocio):
            services.pagar_comisiones(self.carlos, timezone.localdate())

    def test_gasto_de_combustible_exige_vehiculo(self):
        self.client.force_login(self.milton)
        hoy = timezone.localdate().isoformat()
        datos = {"categoria": "combustible", "descripcion": "Nafta", "importe": "200.000", "fecha": hoy, "vence": hoy,
                 "km": "45.000", "litros": "30,5"}
        respuesta = self.client.post(reverse("pagar_nueva"), datos)
        self.assertContains(respuesta, "Elija el vehículo")
        camion = Vehiculo.objects.create(nombre="Hilux")
        self.client.post(reverse("pagar_nueva"), dict(datos, vehiculo=camion.pk, ya_pagada="on"))
        gasto = CuentaPagar.objects.get()
        self.assertEqual((gasto.importe, gasto.vehiculo, gasto.pagada_el), (200000, camion, timezone.localdate()))
        self.assertContains(self.client.get(reverse("informe_vehiculos")), "200.000")

    def test_informe_de_ventas_muestra_ganancia(self):
        self.client.force_login(self.milton)
        services.crear_venta(self.milton, self.cliente, self.item(2), Venta.CONTADO)
        html = self.client.get(reverse("informe_ventas")).content.decode()
        for esperado in ("165.000", "150.000", "15.000", "50.000"):
            self.assertIn(esperado, html)

    def test_informe_de_material_y_stock(self):
        self.client.force_login(self.milton)
        services.salida_material(self.rosa, self.cliente, self.item(4))
        self.assertContains(self.client.get(reverse("informe_material")), "220.000")
        self.assertContains(self.client.get(reverse("informe_stock")), "440.000")  # quedan 8 x 55.000


def planilla(filas, nombre="planilla.xlsx"):
    libro = Workbook()
    for fila in filas:
        libro.active.append(fila)
    salida = io.BytesIO()
    libro.save(salida)
    return SimpleUploadedFile(nombre, salida.getvalue())


class PlanillaTests(Base):
    TITULOS = [t for _, t, _ in importar.COLUMNAS[importar.PRODUCTOS]]

    def test_importa_productos_y_salta_los_que_ya_existen(self):
        archivo = planilla([
            self.TITULOS,
            ["Lavandina", "1 litro", "lav-1l", "A-2", 6600, 9900, 8800, 11000, 60],
            ["Lavandina", "5 litros", "LAV-5L", "A-2", "", "41.800", "38.500", "46.200", ""],
            ["Detergente", "5 litros", "DET-5L", "A-1", 1, 2, 2, 2, 99],
        ])
        resultado = importar.importar_productos(archivo, self.milton)
        self.assertEqual(resultado, {"nuevos": 2, "ya_estaban": 1})
        chica, grande = Variante.objects.get(codigo="LAV-1L"), Variante.objects.get(codigo="LAV-5L")
        self.assertEqual(chica.producto, grande.producto)
        self.assertEqual((chica.stock, chica.costo, grande.precio, grande.costo, grande.stock), (60, 6600, 41800, None, 0))
        self.det.refresh_from_db()
        self.assertEqual((self.det.precio, self.det.stock), (82500, 12))

    def test_un_error_no_guarda_nada(self):
        archivo = planilla([
            self.TITULOS,
            ["Lavandina", "1 litro", "LAV-1L", "A-2", 6600, 9900, 8800, 11000, 60],
            ["Escoba", "", "ESC-01", "C-1", 16500, 27500, 30000, 33000, 9],
            ["Trapo", "", "", "", "", 82.5, 1, 100, ""],
        ])
        with self.assertRaises(importar.ErrorPlanilla) as error:
            importar.importar_productos(archivo, self.milton)
        self.assertEqual(len(error.exception.errores), 3)
        self.assertFalse(Variante.objects.filter(codigo="LAV-1L").exists())

    def test_importa_contratos_y_crea_clientes(self):
        self.client.force_login(self.milton)
        archivo = planilla([
            [t for _, t, _ in importar.COLUMNAS[importar.CONTRATOS]],
            ["Colegio San Roque", "555", "Palma 456", "Limpieza diaria", 1000000, 10],
            ["la estrella", "", "", "Limpieza semanal", "500.000", ""],
        ])
        respuesta = self.client.post(reverse("importar"), {"tipo": "contratos", "archivo": archivo})
        self.assertContains(respuesta, "2 contratos nuevos")
        self.assertEqual(Cliente.objects.count(), 2)
        self.assertEqual(Contrato.objects.get(cliente=self.cliente).valor, 500000)
        self.assertEqual(CuentaCobrar.objects.count(), 2)  # ya generó la mensualidad de este mes

    def test_csv_con_punto_y_coma(self):
        texto = "Producto;Código;Precio de venta con IVA;Precio mínimo con IVA;Precio máximo con IVA\nTrapo;TRA-1;5000;4000;6000\n"
        archivo = SimpleUploadedFile("p.csv", texto.encode("utf-8-sig"))
        self.assertEqual(importar.importar_productos(archivo, self.milton)["nuevos"], 1)


class RespaldoTests(TransactionTestCase):
    # Sin la transacción abierta de TestCase: backup() usa otra conexión y necesita los datos ya guardados.
    setUp = Base.setUp

    def test_solo_el_administrador_baja_la_copia(self):
        self.client.force_login(self.rosa)
        self.assertRedirects(self.client.get(reverse("copia")), reverse("inicio"))
        self.client.force_login(self.milton)
        self.assertEqual(self.client.get(reverse("copia")).status_code, 200)
        respuesta = self.client.post(reverse("copia"))
        self.assertIn("attachment", respuesta["Content-Disposition"])
        datos = b"".join(respuesta.streaming_content)  # se puede leer una sola vez
        self.assertEqual(datos[:2], b"\x1f\x8b")  # archivo gzip
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "restaurada.sqlite3"
            base.write_bytes(gzip.decompress(datos))
            with contextlib.closing(sqlite3.connect(base)) as con:
                def q(sql):
                    return con.execute(sql).fetchall()

                self.assertEqual(q("PRAGMA integrity_check"), [("ok",)])
                self.assertEqual(q("PRAGMA foreign_key_check"), [])
                self.assertEqual(q("select username from core_usuario order by 1"), [("milton",), ("rosa",)])
                self.assertEqual(q("select nombre from core_cliente"), [("La Estrella",)])
                self.assertEqual(q("select nombre from core_proveedor"), [("Guaraní",)])
                self.assertEqual(q("select nombre from core_vendedor"), [("Carlos",)])
                self.assertEqual(q("select codigo, stock, precio, costo from core_variante"),
                                 [("DET-5L", 12, 82500, 55000)])


SERVIDOR = Path("/opt/educhi").exists() or Path("/data/educhi.sqlite3").exists()

# Sustituto de "docker" para probar ligar-copia.sh sin Docker: anota lo que recibe.
DOCKER_FALSO = """#!/bin/sh
echo "ARGS $*" >> "$LOG"
case "$*" in
  *"copia_externa estado"*) echo listo ;;
  *"copia_externa destinatario"*) cat >> "$LOG"; echo "$PUB" ;;
  *"manage.py respaldo"*) exit "${FALLA:-0}" ;;
esac
"""


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen") and shutil.which("rclone") and not SERVIDOR,
                     "necesita age y rclone, fuera del servidor")
class ExternoTests(Base):
    """Datos y claves ficticias, creadas en una carpeta temporal y borradas al terminar."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.clave, self.publica = self.par("a")
        entorno = mock.patch.dict(os.environ, {
            "EDUCHI_AGE_PUBLICA": self.publica, "EDUCHI_RESPALDOS_DIR": str(self.tmp / "local"),
            "EDUCHI_EXTERNO_DESTINO": str(self.tmp / "afuera")})
        entorno.start()
        self.addCleanup(entorno.stop)
        os.environ.pop("EDUCHI_EXTERNO_APAGAR", None)
        self.diarias, self.mensuales = self.tmp / "afuera" / "diarias", self.tmp / "afuera" / "mensuales"

    def par(self, nombre, *opciones):
        clave = self.tmp / f"ficticia-{nombre}.txt"
        subprocess.run(["age-keygen", *opciones, "-o", clave], check=True, capture_output=True)
        publica = subprocess.run(["age-keygen", "-y", clave], check=True, capture_output=True, text=True).stdout.strip()
        return clave, publica

    def privada(self):
        return self.clave.read_text().strip().splitlines()[-1]

    def copia(self, hora="0100", valor=7):
        base = self.tmp / f"base-{hora}-{valor}.sqlite3"
        con = sqlite3.connect(base)
        con.execute("create table if not exists core_venta (x)")
        con.execute("insert into core_venta values (?)", [valor])
        con.commit()
        con.close()
        archivo = respaldo.carpeta() / f"educhi-2026-12-30-{hora}.sqlite3.gz"
        with gzip.open(archivo, "wb") as salida:
            salida.write(base.read_bytes())
        return archivo

    def vieja(self, carpeta, nombre="educhi-2020-01-01-0000.sqlite3.gz.age"):
        archivo = carpeta / nombre
        archivo.parent.mkdir(parents=True, exist_ok=True)
        archivo.write_text("vieja")
        os.utime(archivo, (0, 0))
        return archivo

    def cifrar_a_mano(self, contenido, nombre, publica=None):
        claro, cifrado = self.tmp / f"{nombre}.claro", self.tmp / f"{nombre}.age"
        claro.write_bytes(contenido)
        # ALLOW_INSECURE: solo para fabricar aquí una copia antigua ficticia.
        subprocess.run(["age", "-r", publica or self.publica, "-o", cifrado, claro], check=True, capture_output=True,
                       env={**os.environ, "AGE_PQC_REQUIRED": "ALLOW_INSECURE"})
        return cifrado

    def verificar(self, pacote, clave, saida, recibo=None):
        orden = [sys.executable, str(Path(settings.BASE_DIR) / "ferramentas" / "verificar_copia.py"), str(pacote),
                 "--identidade", str(clave), "--saida", str(self.tmp / saida)]
        orden += ["--recibo", str(recibo)] if recibo else ["--sem-recibo"]
        return subprocess.run(orden, capture_output=True, text=True)

    def test_cifra_envia_con_recibo_y_se_puede_restaurar(self):
        archivo = self.copia()
        externo.enviar(archivo)
        (enviada,) = self.diarias.iterdir()
        recibo = json.loads((self.tmp / "afuera" / "recibos" / f"{enviada.name}.json").read_text())
        self.assertEqual(recibo["sha256_cifrado"], externo._huella(enviada))
        self.assertEqual(recibo["sha256_gzip"], externo._huella(archivo))
        self.assertEqual(recibo["destinatario"], self.publica)
        self.assertTrue(enviada.read_bytes().startswith(b"age-encryption.org/v1\n-> mlkem768x25519 "))
        abierta = subprocess.run(["age", "-d", "-i", self.clave, enviada], check=True, capture_output=True).stdout
        self.assertEqual(gzip.decompress(abierta), gzip.decompress(archivo.read_bytes()))
        self.assertFalse(externo.situacion()["falla"])

    def test_envio_distinto_no_cuenta_como_hecho(self):
        original = externo._correr

        def alterado(*orden):
            return "0" * 32 + "  x\n" if orden[:2] == ("rclone", "md5sum") else original(*orden)

        with mock.patch.object(externo, "_correr", side_effect=alterado), self.assertRaises(RuntimeError):
            externo.enviar(self.copia())
        self.assertIsNone(externo.situacion()["ultimo"])
        self.assertTrue(externo.situacion()["falla"])

    def test_por_defecto_no_borra_ni_sobrescribe(self):
        diaria = self.vieja(self.diarias)
        mensual = self.vieja(self.mensuales, f"educhi-{timezone.localdate():%Y-%m}.sqlite3.gz.age")
        archivo = self.copia()
        externo.enviar(archivo)
        externo.enviar(archivo)
        self.assertEqual((diaria.read_text(), mensual.read_text()), ("vieja", "vieja"))
        self.assertEqual(len(list(self.diarias.iterdir())), 3)  # la vieja y dos nuevas, con nombres distintos
        self.assertEqual(list(self.mensuales.iterdir()), [mensual])

    def test_copia_mensual_se_crea_una_sola_vez(self):
        externo.enviar(self.copia("0100"))
        (primera,) = self.mensuales.iterdir()
        huella = externo._huella(primera)
        externo.enviar(self.copia("0200"))
        self.assertEqual(list(self.mensuales.iterdir()), [primera])
        self.assertEqual(externo._huella(primera), huella)

    def test_retencion_solo_con_aval_explicito(self):
        vieja, ajena = self.vieja(self.diarias), self.vieja(self.diarias, "otra-cosa.txt")
        recibo = self.vieja(self.tmp / "afuera" / "recibos", "educhi-2020.json")
        for valor in ("0", "si", "true", " 1"):
            with mock.patch.dict(os.environ, {"EDUCHI_EXTERNO_APAGAR": valor}):
                externo.enviar(self.copia())
            self.assertTrue(vieja.exists(), valor)
        with mock.patch.dict(os.environ, {"EDUCHI_EXTERNO_APAGAR": "1"}):
            externo.enviar(self.copia())
        self.assertFalse(vieja.exists())
        self.assertTrue(ajena.exists())
        self.assertTrue(recibo.exists())

    def test_con_retencion_encendida_una_falla_no_borra(self):
        vieja = self.vieja(self.diarias)
        with mock.patch.dict(os.environ, {"EDUCHI_EXTERNO_APAGAR": "1"}), \
                mock.patch.object(externo, "_subir", side_effect=RuntimeError("corte")), \
                self.assertRaises(RuntimeError):
            externo.enviar(self.copia())
        self.assertTrue(vieja.exists())

    def test_una_falla_avisa_al_administrador_y_no_borra_nada(self):
        externo.enviar(self.copia())
        ultimo = externo.situacion()["ultimo"]
        antes = sorted(self.diarias.iterdir())
        with mock.patch.dict(os.environ, {"EDUCHI_EXTERNO_DESTINO": "noexiste:x"}), self.assertRaises(RuntimeError):
            externo.enviar(self.copia())
        self.assertEqual((externo.situacion()["falla"], externo.situacion()["ultimo"]), (True, ultimo))
        self.assertEqual(sorted(self.diarias.iterdir()), antes)
        self.client.force_login(self.milton)
        self.assertContains(self.client.get(reverse("inicio")), "copia de seguridad externa no se está enviando")
        self.client.force_login(self.rosa)
        self.assertNotContains(self.client.get(reverse("inicio")), "copia de seguridad externa")

    def test_clave_privada_configurada_falla_sin_repetirla(self):
        with mock.patch.dict(os.environ, {"EDUCHI_AGE_PUBLICA": self.privada()}), \
                self.assertRaises(RuntimeError) as error:
            externo.enviar(self.copia())
        self.assertNotIn(self.privada(), str(error.exception))
        self.assertNotIn(self.privada(), (self.tmp / "local" / "externo.json").read_text())
        self.assertFalse((self.tmp / "afuera").exists())

    def paso(self, nombre, entrada=""):
        salida = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(entrada)):
            call_command("copia_externa", nombre, stdout=salida)
        return salida.getvalue().strip()

    def test_destinatario_solo_publica_y_no_existe_probar(self):
        self.assertEqual(self.paso("destinatario", self.publica + "\n"), self.publica)
        self.assertEqual(len(self.publica), externo.LARGO)

        def cambiada(i):  # misma forma, un carácter distinto: solo la suma de control de age lo nota
            return self.publica[:i] + ("p" if self.publica[i] == "q" else "q") + self.publica[i + 1:]

        _, antigua = self.par("antigua", "-pq=false")
        malas = {"privada": self.privada(), "antigua": antigua, "sin el final": self.publica[:-1],
                 "cortada en 1024": self.publica[:1024], "en dos lineas": self.publica[:1000] + "\n" + self.publica[1000:],
                 "cambiada al final": cambiada(1958), "cambiada al medio": cambiada(980), "otra": "cualquier cosa", "vacia": ""}
        for nombre, mala in malas.items():
            with self.subTest(nombre), self.assertRaises(CommandError) as error:
                self.paso("destinatario", mala + "\n")
            if mala:
                self.assertNotIn(mala.splitlines()[0], str(error.exception), nombre)
        with self.assertRaises(CommandError):
            self.paso("probar")

    def test_el_servidor_no_genera_ni_descifra(self):
        for ruta in ("deploy/ligar-copia.sh", "core/externo.py", "core/management/commands/copia_externa.py", "Dockerfile"):
            texto = (Path(settings.BASE_DIR) / ruta).read_text()
            for prohibido in ("age-keygen", '"-d"', "age -d"):
                self.assertNotIn(prohibido, texto, ruta)

    def test_generacion_legada_y_nueva(self):
        legado = self.copia("0100", 1)
        clave_a, publica_a = self.par("anterior", "-pq=false")
        legada = self.cifrar_a_mano(legado.read_bytes(), "legada", publica_a)  # clave antigua, sin recibo
        self.assertIn(b"\n-> X25519 ", legada.read_bytes()[:100])
        huella = externo._huella(legada)
        clave_b, publica_b = self.par("b")
        with mock.patch.dict(os.environ, {"EDUCHI_AGE_PUBLICA": publica_b}):
            externo.enviar(self.copia("0200", 2))
        (nueva,) = self.diarias.iterdir()
        self.assertNotEqual(self.verificar(legada, clave_b, "x").returncode, 0)  # la clave nueva no abre la antigua
        r = self.verificar(legada, clave_a, "v")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(externo._huella(legada), huella)
        r = self.verificar(nueva, clave_b, "n", self.tmp / "afuera" / "recibos" / f"{nueva.name}.json")
        self.assertEqual(r.returncode, 0, r.stderr)
        for carpeta, valor in (("v", 1), ("n", 2)):
            con = sqlite3.connect(self.tmp / carpeta / "educhi.sqlite3")
            self.assertEqual(con.execute("select x from core_venta").fetchone(), (valor,))
            con.close()

    def test_verificador_rechaza_sin_sobrescribir(self):
        externo.enviar(self.copia())
        (pacote,) = self.diarias.iterdir()
        recibo = self.tmp / "afuera" / "recibos" / f"{pacote.name}.json"
        otra, _ = self.par("otra")
        self.assertNotEqual(self.verificar(pacote, otra, "m1").returncode, 0)

        alterado = self.tmp / "alterado.age"
        alterado.write_bytes(pacote.read_bytes() + b"x")
        self.assertNotEqual(self.verificar(alterado, self.clave, "m2", recibo).returncode, 0)
        self.assertFalse((self.tmp / "m2").exists())

        (self.tmp / "ocupada").mkdir()
        (self.tmp / "ocupada" / "educhi.sqlite3").write_text("no tocar")
        self.assertNotEqual(self.verificar(pacote, self.clave, "ocupada", recibo).returncode, 0)
        self.assertEqual((self.tmp / "ocupada" / "educhi.sqlite3").read_text(), "no tocar")

        for nombre, contenido in (("sin-gzip", b"texto"), ("sin-base", gzip.compress(b"texto" * 100)),
                                  ("vacia", gzip.compress(b""))):
            r = self.verificar(self.cifrar_a_mano(contenido, nombre), self.clave, f"m-{nombre}")
            self.assertNotEqual(r.returncode, 0, nombre)
            self.assertIn("FALHOU", r.stderr, nombre)

    def test_clave_antigua_no_cifra_y_no_toca_nada(self):
        diaria = self.vieja(self.diarias)
        _, antigua = self.par("antigua", "-pq=false")
        with mock.patch.dict(os.environ, {"EDUCHI_AGE_PUBLICA": antigua, "EDUCHI_EXTERNO_APAGAR": "1"}), \
                self.assertRaises(RuntimeError):
            externo.enviar(self.copia())
        # Aunque se salteara la forma y el entorno dijera lo contrario, age tampoco cifra con ella.
        with mock.patch.dict(os.environ, {"AGE_PQC_REQUIRED": "ALLOW_INSECURE"}), \
                mock.patch.object(externo, "publica", return_value=antigua), self.assertRaises(RuntimeError) as error:
            externo.enviar(self.copia())
        self.assertIn("age falló", str(error.exception))
        self.assertEqual([p.read_text() for p in self.diarias.iterdir()], ["vieja"])
        self.assertTrue(diaria.exists())
        self.assertFalse(self.mensuales.exists())
        self.assertTrue(externo.situacion()["falla"])

    def script(self, env, entrada, *args, falla="0", pub=None):
        """Corre ligar-copia.sh sobre una carpeta temporal, con un docker falso en el PATH."""
        raiz = Path(tempfile.mkdtemp(dir=self.tmp))
        (raiz / "deploy").mkdir()
        (raiz / "bin").mkdir()
        shutil.copy(Path(settings.BASE_DIR) / "deploy" / "ligar-copia.sh", raiz / "deploy")
        (raiz / ".env").write_text(env)
        (raiz / "bin" / "docker").write_text(DOCKER_FALSO)
        (raiz / "bin" / "docker").chmod(0o755)
        registro = raiz / "registro"
        entorno = {"PATH": f"{raiz / 'bin'}:{os.environ['PATH']}", "LOG": str(registro), "FALLA": falla,
                   "PUB": pub or self.par(raiz.name)[1]}
        r = subprocess.run(["bash", str(raiz / "deploy" / "ligar-copia.sh"), *args], input=entrada, env=entorno,
                           capture_output=True, text=True, timeout=60)
        return r, (raiz / ".env").read_text(), registro.read_text(), entorno["PUB"]

    def test_script_rechaza_la_privada_sin_pasarla_a_nadie(self):
        r, env, registro, _ = self.script("OTRA=1\n", self.privada() + "\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("RECUSADO", r.stdout)
        self.assertEqual(env, "OTRA=1\n")
        for texto in (r.stdout, r.stderr, registro):
            self.assertNotIn(self.privada(), texto)

    def test_script_no_cambia_sin_confirmacion_y_vuelve_atras_si_falla(self):
        antes = f"EDUCHI_AGE_PUBLICA={self.publica}\nEDUCHI_EXTERNO_DESTINO=otro:x\n"
        r, env, registro, _ = self.script(antes, "x\nnao\n", "--trocar-chave")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(env, antes)
        self.assertNotIn(" up ", registro)
        r, env, registro, nueva = self.script(antes, "x\nsim\n", "--trocar-chave", falla="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(sorted(env.splitlines()), sorted(antes.splitlines()))
        self.assertNotIn(nueva, env)
        self.assertNotIn(" up ", registro)

    def test_script_cambia_la_antigua_y_guarda_la_nueva_entera(self):
        _, antigua = self.par("antigua", "-pq=false")
        antes = f"OTRA=1\nEDUCHI_AGE_PUBLICA={antigua}\nEDUCHI_EXTERNO_DESTINO=otro:x\n"
        # Sin --trocar-chave: por ser del formato antiguo, igual pide una nueva. Si se cancela, no cambia nada.
        r, env, registro, _ = self.script(antes, self.publica + "\nnao\n", pub=self.publica)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(env, antes)
        r, env, registro, _ = self.script(antes, self.publica + "\nsim\n", pub=self.publica)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(self.publica + "\n", registro)  # lo pegado llegó entero a la validación
        self.assertEqual(sorted(env.splitlines()),
                         sorted(["OTRA=1", f"EDUCHI_AGE_PUBLICA={self.publica}", "EDUCHI_EXTERNO_DESTINO=otro:x"]))
        self.assertIn(hashlib.sha256(self.publica.encode()).hexdigest(), r.stdout)
        self.assertIn(" up ", registro)

    def test_autorizar_drive(self):
        with mock.patch.dict(os.environ, {"RCLONE_CONFIG": str(self.tmp / "rclone.conf")}):
            self.assertEqual(self.paso("estado"), "sin-cliente")
            with self.assertRaises(CommandError):
                self.paso("cliente", "cualquier cosa")
            self.paso("cliente", "12-abc.apps.googleusercontent.com\nGOCSPX-x_y-1\n")
            self.assertEqual((self.tmp / "rclone.conf").stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.paso("estado"), "sin-permiso")
            linea, enlace = self.paso("enlace").splitlines()
            pedido = urllib.parse.parse_qs(urllib.parse.urlparse(enlace).query)
            self.assertNotIn("GOCSPX", enlace)
            with self.assertRaises(CommandError):
                self.paso("autorizar", f"{linea}\nhttp://127.0.0.1:53682/?state=otro&code=c\n")
            respuesta = {"access_token": "a", "refresh_token": "r%", "expires_in": 3599, "scope": pedido["scope"][0]}
            with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(respuesta).encode())) as red:
                self.paso("autorizar", f"{linea}\nhttp://127.0.0.1:53682/?state={pedido['state'][0]}&code=4%2Fc&scope=x\n")
            self.assertEqual(urllib.parse.parse_qs(red.call_args[0][1].decode())["code"], ["4/c"])
            self.assertEqual(self.paso("estado"), "listo")
            leida = subprocess.run(["rclone", "config", "dump"], check=True, capture_output=True, text=True).stdout
            self.assertEqual(json.loads(json.loads(leida)["drive"]["token"])["refresh_token"], "r%")


class VehiculoTests(Base):
    def setUp(self):
        super().setUp()
        self.camion = Vehiculo.objects.create(nombre="Hilux", chapa="ABC 123")
        self.client.force_login(self.milton)

    def carga(self, km, litros, importe, dias=0, **extra):
        datos = {"fecha": (timezone.localdate() - timedelta(days=dias)).isoformat(), "km": km, "litros": litros,
                 "importe": importe}
        datos.update(extra)
        return self.client.post(reverse("vehiculo_combustible", args=[self.camion.pk]), datos)

    def test_consumo_promedio_y_costo_por_km(self):
        self.carga("10.000", "40", "300.000", dias=20)
        self.carga("10.400", "40", "320.000", dias=10)       # 400 km con 40 l = 10 km/l
        self.carga("10.900", "60,5", "480.000", a_credito="on")   # 500 km con 60,5 l
        CuentaPagar.objects.create(categoria="aceite", importe=250000, vence=timezone.localdate(), vehiculo=self.camion,
                                   fecha=timezone.localdate() - timedelta(days=5), usuario=self.milton, km=10600)
        r = services.consumo_vehiculo(self.camion)
        self.assertEqual(r["recorrido"], 900)
        self.assertEqual(round(r["km_por_litro"], 2), round(Decimal(900) / Decimal("100.5"), 2))
        self.assertEqual(r["costo_km_combustible"], round(800000 / 900))
        self.assertEqual(r["costo_km_total"], round(1050000 / 900))
        self.assertEqual((r["costo_km_aceite"], r["costo_km_mantenimiento"]), (round(250000 / 900), 0))
        self.assertEqual((r["km_actual"], r["km_desde_aceite"]), (10900, 300))
        ultima, media, primera = r["cargas"]
        self.assertEqual((media.km_previo, media.recorrido, media.km_por_litro), (10000, 400, Decimal(10)))
        self.assertIsNone(primera.km_por_litro)
        # Pagada al contado por defecto; "todavía no se pagó" la deja abierta.
        self.assertEqual(CuentaPagar.objects.filter(pagada_el__isnull=True, categoria="combustible").count(), 1)
        html = self.client.get(reverse("vehiculo", args=[self.camion.pk])).content.decode()
        for esperado in ("9,0 km por litro", "Gs. 1.167", "10.400", "hace 300 km"):
            self.assertIn(esperado, html)
        self.assertContains(self.client.get(reverse("informe_vehiculos")), "9,0")

    def test_km_no_puede_bajar(self):
        self.carga("10.000", "40", "300.000")
        respuesta = self.carga("9.500", "40", "300.000")
        self.assertContains(respuesta, "mayor que el anterior (10.000 km)")
        self.assertEqual(CuentaPagar.objects.count(), 1)

    def test_combustible_en_cuentas_a_pagar_exige_km_y_litros(self):
        hoy = timezone.localdate().isoformat()
        respuesta = self.client.post(reverse("pagar_nueva"), {
            "categoria": "combustible", "importe": "100.000", "fecha": hoy, "vence": hoy, "vehiculo": self.camion.pk,
        })
        self.assertContains(respuesta, "Escriba el kilometraje")
        self.assertContains(respuesta, "Escriba los litros")
