"""Reglas de negocio: todo lo que mueve stock o dinero pasa por acá."""
import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from .models import Contrato, CuentaCobrar, CuentaPagar, Movimiento, Reajuste, Variante, Venta, VentaItem

PLAZO_DIAS = 30


class ErrorNegocio(Exception):
    """Mensaje para mostrar tal cual al usuario."""


def gs(n):
    return "Gs. " + f"{int(n):,}".replace(",", ".")


def _mover(variante, tipo, cantidad, usuario, **extra):
    nuevo = variante.stock + cantidad
    if nuevo < 0:
        raise ErrorNegocio(f"No hay stock suficiente de {variante.descripcion}: quedan {variante.stock}.")
    variante.stock = nuevo
    variante.save(update_fields=["stock"])
    return Movimiento.objects.create(
        variante=variante, tipo=tipo, cantidad=cantidad, stock_despues=nuevo, usuario=usuario, **extra
    )


def _lineas(items):
    """Valida y junta las líneas repetidas. Devuelve [(variante, cantidad, precio o None)]."""
    juntas = {}
    for it in items:
        try:
            vid, cant = int(it["id"]), int(it["cantidad"])
        except (KeyError, TypeError, ValueError):
            raise ErrorNegocio("Hay un producto con datos incorrectos. Vuelva a cargarlo.")
        if cant <= 0:
            raise ErrorNegocio("La cantidad tiene que ser 1 o más.")
        precio = it.get("precio")
        previo = juntas.get(vid)
        juntas[vid] = (cant + (previo[0] if previo else 0), precio)
    if not juntas:
        raise ErrorNegocio("Agregue al menos un producto.")
    lineas = []
    for vid, (cant, precio) in juntas.items():
        variante = (
            Variante.objects.select_for_update().select_related("producto").filter(pk=vid, activo=True).first()
        )
        if variante is None:
            raise ErrorNegocio("Uno de los productos ya no existe. Vuelva a cargarlo.")
        lineas.append((variante, cant, precio))
    return lineas


@transaction.atomic
def crear_venta(usuario, cliente, items, forma_pago, vence=None, vendedor=None):
    hoy = timezone.localdate()
    lineas = []
    for variante, cant, precio in _lineas(items):
        # El perfil restringido vende siempre al precio registrado.
        if not usuario.es_completo or precio is None:
            precio = variante.precio
        try:
            precio = int(precio)
        except (TypeError, ValueError):
            raise ErrorNegocio(f"El precio de {variante.descripcion} no es válido.")
        if precio < variante.precio_min:
            raise ErrorNegocio(
                f"No se puede vender {variante.descripcion} por menos de {gs(variante.precio_min)}."
            )
        lineas.append((variante, cant, precio))

    if forma_pago == Venta.CREDITO:
        if not (usuario.es_completo and vence):
            vence = hoy + timedelta(days=PLAZO_DIAS)
        if vence < hoy:
            raise ErrorNegocio("La fecha de vencimiento no puede ser anterior a hoy.")
    elif forma_pago == Venta.CONTADO:
        vence = None
    else:
        raise ErrorNegocio("Elija la forma de pago.")

    total = sum(cant * precio for _, cant, precio in lineas)
    pct = vendedor.comision_pct if vendedor else Decimal(0)
    comision = int((Decimal(total) * pct / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    numero = (Venta.objects.aggregate(m=Max("numero"))["m"] or 0) + 1
    venta = Venta.objects.create(
        numero=numero, cliente=cliente, forma_pago=forma_pago, vence=vence, vendedor=vendedor,
        comision_pct=pct, comision=comision, total=total, usuario=usuario,
    )
    for variante, cant, precio in lineas:
        VentaItem.objects.create(
            venta=venta, variante=variante, codigo=variante.codigo, descripcion=variante.descripcion,
            cantidad=cant, precio=precio, costo=variante.costo,
        )
        _mover(variante, Movimiento.VENTA, -cant, usuario, venta=venta, cliente=cliente)
    if forma_pago == Venta.CREDITO:
        CuentaCobrar.objects.create(
            cliente=cliente, venta=venta, concepto=str(venta), importe=total, vence=vence
        )
    return venta


@transaction.atomic
def anular_venta(venta, usuario, motivo):
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErrorNegocio("Escriba el motivo de la anulación.")
    venta = Venta.objects.select_for_update().get(pk=venta.pk)
    if venta.anulada:
        raise ErrorNegocio("Esta venta ya estaba anulada.")
    cuenta = CuentaCobrar.objects.filter(venta=venta).first()
    if cuenta:
        if cuenta.cobrada_el:
            raise ErrorNegocio("Esta venta ya fue cobrada. Primero deshaga el cobro en Cuentas a cobrar.")
        cuenta.delete()
    for item in venta.items.select_related("variante__producto"):
        variante = Variante.objects.select_for_update().select_related("producto").get(pk=item.variante_id)
        _mover(variante, Movimiento.ANULACION, item.cantidad, usuario, venta=venta, motivo=motivo)
    venta.anulada = True
    venta.anulada_el = timezone.now()
    venta.anulada_por = usuario
    venta.anulada_motivo = motivo
    venta.save()
    return venta


@transaction.atomic
def registrar_entrada(usuario, variante, cantidad, proveedor=None, costo=None):
    if cantidad <= 0:
        raise ErrorNegocio("La cantidad tiene que ser 1 o más.")
    variante = Variante.objects.select_for_update().select_related("producto").get(pk=variante.pk)
    # El perfil restringido registra solo la cantidad.
    if not usuario.es_completo:
        costo = None
    mov = _mover(variante, Movimiento.ENTRADA, cantidad, usuario, proveedor=proveedor, costo=costo)
    if costo is not None:
        variante.costo = costo
        variante.save(update_fields=["costo"])
    return mov


@transaction.atomic
def cargar_costo(movimiento, costo, proveedor=None):
    """La administración completa el costo de una entrada registrada sin costo."""
    if costo is None or costo <= 0:
        raise ErrorNegocio("Escriba el costo.")
    movimiento.costo = costo
    if proveedor is not None:
        movimiento.proveedor = proveedor
    movimiento.save(update_fields=["costo", "proveedor"])
    # El costo del producto es el de la última compra.
    hay_mas_nueva = Movimiento.objects.filter(
        variante=movimiento.variante, tipo=Movimiento.ENTRADA, costo__isnull=False, fecha__gt=movimiento.fecha
    ).exists()
    if not hay_mas_nueva:
        Variante.objects.filter(pk=movimiento.variante_id).update(costo=costo)
    return movimiento


@transaction.atomic
def salida_material(usuario, cliente, items):
    """Material incluido en el contrato: baja el stock y suma al consumo del cliente, sin cobro."""
    movimientos = []
    for variante, cant, _ in _lineas(items):
        movimientos.append(
            _mover(variante, Movimiento.MATERIAL, -cant, usuario, cliente=cliente, costo=variante.costo)
        )
    return movimientos


@transaction.atomic
def ajustar_stock(usuario, variante, stock_contado, motivo):
    motivo = (motivo or "").strip()
    if not motivo:
        raise ErrorNegocio("Escriba el motivo del ajuste.")
    if stock_contado < 0:
        raise ErrorNegocio("El stock no puede ser negativo.")
    variante = Variante.objects.select_for_update().select_related("producto").get(pk=variante.pk)
    diferencia = stock_contado - variante.stock
    if diferencia == 0:
        raise ErrorNegocio("El stock ya es ese. No hay nada que ajustar.")
    return _mover(variante, Movimiento.AJUSTE, diferencia, usuario, motivo=motivo)


@transaction.atomic
def cobrar(cuenta, usuario, fecha):
    if cuenta.cobrada_el:
        raise ErrorNegocio("Esta cuenta ya estaba cobrada.")
    if fecha > timezone.localdate():
        raise ErrorNegocio("La fecha del cobro no puede ser futura.")
    cuenta.cobrada_el = fecha
    cuenta.cobrada_por = usuario
    cuenta.save(update_fields=["cobrada_el", "cobrada_por"])
    return cuenta


@transaction.atomic
def deshacer_cobro(cuenta):
    cuenta.cobrada_el = None
    cuenta.cobrada_por = None
    cuenta.save(update_fields=["cobrada_el", "cobrada_por"])
    return cuenta


# --- contratos ---------------------------------------------------------------

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]


def _mes_siguiente(d):
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def _dia(anio, mes, dia):
    """El día pedido dentro de ese mes; si el mes es más corto, su último día."""
    return date(anio, mes, min(dia, calendar.monthrange(anio, mes)[1]))


@transaction.atomic
def generar_mensualidades(hoy=None):
    """Crea la cuenta a cobrar del mes de cada contrato. Se puede llamar muchas veces: no repite.

    El servicio de un mes vence el día fijado del contrato en el mes siguiente.
    """
    hoy = hoy or timezone.localdate()
    este_mes = hoy.replace(day=1)
    creadas = 0
    pendientes = Contrato.objects.filter(inicio__lte=hoy).filter(
        Q(generado_hasta__isnull=True) | Q(generado_hasta__lt=este_mes)
    )
    if not pendientes.exists():
        return 0
    contratos = pendientes.select_for_update().select_related("cliente")
    for contrato in contratos:
        hasta = este_mes
        if contrato.terminado_el:
            hasta = min(hasta, contrato.terminado_el.replace(day=1))
        elif not contrato.activo:
            continue
        periodo = _mes_siguiente(contrato.generado_hasta) if contrato.generado_hasta else contrato.inicio.replace(day=1)
        if periodo > hasta:
            continue
        while periodo <= hasta:
            vence_mes = _mes_siguiente(periodo)
            _, nueva = CuentaCobrar.objects.get_or_create(
                contrato=contrato, periodo=periodo,
                defaults={
                    "cliente": contrato.cliente,
                    "concepto": f"Contrato · {MESES[periodo.month - 1]} {periodo.year}",
                    "importe": contrato.total,
                    "vence": _dia(vence_mes.year, vence_mes.month, contrato.dia_vencimiento),
                },
            )
            creadas += nueva
            contrato.generado_hasta = periodo
            periodo = _mes_siguiente(periodo)
        contrato.save(update_fields=["generado_hasta"])
    return creadas


@transaction.atomic
def terminar_contrato(contrato, fecha=None):
    """Deja de generar cobros después del mes de la fecha indicada."""
    generar_mensualidades()
    contrato.refresh_from_db()
    contrato.activo = False
    contrato.terminado_el = fecha or timezone.localdate()
    contrato.save(update_fields=["activo", "terminado_el"])
    return contrato


@transaction.atomic
def reajustar_contratos(usuario, porcentajes, fecha=None):
    """porcentajes: {id del contrato: Decimal}. Cambia el valor mensual de ahí en adelante."""
    fecha = fecha or timezone.localdate()
    # Las cuentas de los meses ya empezados quedan con el valor anterior.
    generar_mensualidades(fecha)
    cambiados = 0
    for contrato in Contrato.objects.select_for_update().filter(pk__in=porcentajes.keys(), activo=True):
        pct = porcentajes[contrato.pk]
        if not pct:
            continue
        if pct <= -100:
            raise ErrorNegocio("El porcentaje de reajuste no es válido.")
        nuevo = int((Decimal(contrato.valor) * (100 + pct) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        Reajuste.objects.create(
            contrato=contrato, fecha=fecha, pct=pct, valor_antes=contrato.valor, valor_despues=nuevo, usuario=usuario
        )
        contrato.valor = nuevo
        contrato.save(update_fields=["valor"])
        cambiados += 1
    return cambiados


# --- cuentas a pagar y comisiones ----------------------------------------------

@transaction.atomic
def pagar(cuenta, usuario, fecha):
    if cuenta.pagada_el:
        raise ErrorNegocio("Esta cuenta ya estaba pagada.")
    if fecha > timezone.localdate():
        raise ErrorNegocio("La fecha del pago no puede ser futura.")
    cuenta.pagada_el = fecha
    cuenta.pagada_por = usuario
    cuenta.save(update_fields=["pagada_el", "pagada_por"])
    return cuenta


@transaction.atomic
def deshacer_pago(cuenta):
    cuenta.pagada_el = None
    cuenta.pagada_por = None
    cuenta.save(update_fields=["pagada_el", "pagada_por"])
    return cuenta


def comisiones_pendientes(vendedor=None):
    ventas = Venta.objects.filter(anulada=False, comision__gt=0, comision_pagada_el__isnull=True)
    return ventas.filter(vendedor=vendedor) if vendedor else ventas


@transaction.atomic
def pagar_comisiones(vendedor, fecha):
    if fecha > timezone.localdate():
        raise ErrorNegocio("La fecha del pago no puede ser futura.")
    pagadas = comisiones_pendientes(vendedor).update(comision_pagada_el=fecha)
    if not pagadas:
        raise ErrorNegocio("Este vendedor no tiene comisiones pendientes.")
    return pagadas


# --- vehículos: consumo de combustible y costo por kilómetro ----------------------

def km_anterior(vehiculo, excluir=None):
    """Último kilometraje registrado del vehículo (en cualquier gasto), o None."""
    gastos = CuentaPagar.objects.filter(vehiculo=vehiculo, km__isnull=False)
    if excluir:
        gastos = gastos.exclude(pk=excluir)
    return gastos.aggregate(m=Max("km"))["m"]


def consumo_vehiculo(vehiculo):
    """Resumen de un vehículo a partir de sus gastos.

    El consumo se calcula entre la primera y la última carga con kilometraje:
    kilómetros recorridos dividido por los litros cargados después de la primera carga.
    Así una carga parcial no distorsiona el promedio; solo el valor de cada carga suelta.
    """
    gastos = list(CuentaPagar.objects.filter(vehiculo=vehiculo).order_by("km", "fecha", "id"))
    cargas = [g for g in gastos if g.categoria == CuentaPagar.COMBUSTIBLE and g.km and g.litros]
    cargas.sort(key=lambda g: g.km)
    previa = None
    for carga in cargas:
        carga.km_previo = previa.km if previa else None
        carga.recorrido = carga.km - previa.km if previa else None
        carga.km_por_litro = (
            Decimal(carga.recorrido) / carga.litros if previa and carga.recorrido > 0 and carga.litros else None
        )
        previa = carga
    resumen = {
        "cargas": cargas[::-1], "km_actual": max((g.km for g in gastos if g.km), default=None),
        "km_por_litro": None, "costo_km_combustible": None, "costo_km_total": None, "recorrido": 0,
        "otros": [g for g in gastos if g.categoria != CuentaPagar.COMBUSTIBLE][::-1],
    }
    aceites = [g for g in gastos if g.categoria == CuentaPagar.ACEITE]
    aceites.sort(key=lambda g: (g.fecha, g.id))
    resumen["ultimo_aceite"] = aceites[-1] if aceites else None
    if resumen["ultimo_aceite"] and resumen["ultimo_aceite"].km and resumen["km_actual"]:
        resumen["km_desde_aceite"] = resumen["km_actual"] - resumen["ultimo_aceite"].km
    if len(cargas) >= 2:
        primera, ultima = cargas[0], cargas[-1]
        recorrido = ultima.km - primera.km
        litros = sum(c.litros for c in cargas[1:])
        combustible = sum(c.importe for c in cargas[1:])
        # Mantenimiento y aceite del mismo tramo, por fecha.
        del_tramo = [g for g in gastos if primera.fecha <= g.fecha <= ultima.fecha]
        aceite = sum(g.importe for g in del_tramo if g.categoria == CuentaPagar.ACEITE)
        mantenimiento = sum(g.importe for g in del_tramo
                            if g.categoria not in (CuentaPagar.COMBUSTIBLE, CuentaPagar.ACEITE))
        if recorrido > 0 and litros:
            resumen.update(
                recorrido=recorrido, km_por_litro=Decimal(recorrido) / litros,
                gasto_combustible=combustible, gasto_mantenimiento=mantenimiento, gasto_aceite=aceite,
                gasto_total=combustible + mantenimiento + aceite,
                costo_km_combustible=round(combustible / recorrido),
                costo_km_mantenimiento=round(mantenimiento / recorrido),
                costo_km_aceite=round(aceite / recorrido),
                costo_km_total=round((combustible + mantenimiento + aceite) / recorrido),
            )
    return resumen
