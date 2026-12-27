"""Reglas de negocio: todo lo que mueve stock o dinero pasa por acá."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import CuentaCobrar, Movimiento, Variante, Venta, VentaItem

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
