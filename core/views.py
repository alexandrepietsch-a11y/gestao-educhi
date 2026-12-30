import json
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import importar as planillas
from . import externo
from . import respaldo as respaldos
from . import services
from .forms import (
    ClienteForm, CombustibleForm, ContratoForm, CuentaPagarForm, PlanillaForm, ProductoForm, ProveedorForm, UsuarioForm,
    VarianteForm, VarianteNuevaForm, VehiculoForm, VendedorForm,
)
from .models import (
    Cliente, Contrato, CuentaCobrar, CuentaPagar, Movimiento, Producto, Proveedor, Usuario, Variante, Vehiculo,
    Vendedor, Venta, VentaItem, sin_iva,
)
from .templatetags.educhi import gs as fgs, miles, pct as fpct
from .services import ErrorNegocio


# --- permisos -------------------------------------------------------------

def _solo(condicion):
    def decorador(vista):
        @wraps(vista)
        @login_required
        def envoltura(request, *args, **kwargs):
            if not condicion(request.user):
                messages.error(request, "Su usuario no tiene permiso para entrar ahí.")
                return redirect("inicio")
            return vista(request, *args, **kwargs)
        return envoltura
    return decorador


completo = _solo(lambda u: u.es_completo)
solo_admin = _solo(lambda u: u.es_admin)


# --- ayudas ---------------------------------------------------------------

def _variantes_json():
    """Datos de los productos para los buscadores. Nunca incluye el costo."""
    variantes = Variante.objects.filter(activo=True, producto__activo=True).select_related("producto")
    return [
        {"id": v.id, "c": v.codigo, "n": v.descripcion, "l": v.producto.ubicacion,
         "p": v.precio, "mi": v.precio_min, "ma": v.precio_max, "s": v.stock}
        for v in variantes
    ]


def _entero(texto, defecto=None):
    try:
        return int(str(texto).replace(".", "").strip())
    except (TypeError, ValueError):
        return defecto


def _fecha(texto):
    try:
        return date.fromisoformat(texto or "")
    except ValueError:
        return None


def _items(request):
    try:
        items = json.loads(request.POST.get("items") or "[]")
    except json.JSONDecodeError:
        items = []
    return items if isinstance(items, list) else []


def _por_anio(filas):
    """Agrupa filas mensuales ({mes, total, n}) por año, del más nuevo al más viejo."""
    anios = []
    for fila in filas:
        if not anios or anios[-1]["anio"] != fila["mes"].year:
            anios.append({"anio": fila["mes"].year, "total": 0, "n": 0, "meses": []})
        anios[-1]["meses"].append(fila)
        anios[-1]["total"] += fila["total"] or 0
        anios[-1]["n"] += fila["n"]
    return anios


# --- inicio ---------------------------------------------------------------

@login_required
def inicio(request):
    ctx = {"hoy": timezone.localdate()}
    if request.user.es_completo:
        hoy = timezone.localdate()
        services.generar_mensualidades()
        semana = CuentaPagar.objects.filter(pagada_el__isnull=True, vence__lte=hoy + timedelta(days=7)).aggregate(
            t=Sum("importe"), n=Count("id")
        )
        ctx.update(a_pagar=semana["t"] or 0, cuentas_pagar=semana["n"])
        de_hoy = Venta.objects.filter(anulada=False, fecha__date=hoy).aggregate(t=Sum("total"), n=Count("id"))
        vencidas = CuentaCobrar.objects.filter(cobrada_el__isnull=True, vence__lt=hoy).aggregate(
            t=Sum("importe"), n=Count("id")
        )
        ctx.update(
            ventas_hoy=de_hoy["t"] or 0, pedidos_hoy=de_hoy["n"],
            vencido=vencidas["t"] or 0, vencidas=vencidas["n"],
            sin_costo=Movimiento.objects.filter(tipo=Movimiento.ENTRADA, costo__isnull=True).count(),
        )
        if request.user.es_admin:
            ctx["externo"] = externo.situacion()
    return render(request, "core/inicio.html", ctx)


# --- ventas ---------------------------------------------------------------

@login_required
def venta_nueva(request):
    usuario = request.user
    vendedores = Vendedor.objects.filter(activo=True)
    propio = vendedores.filter(usuario=usuario).first()
    estado = {
        "cliente": _entero(request.GET.get("cliente")),
        "forma_pago": Venta.CONTADO,
        "vence": (timezone.localdate() + timedelta(days=services.PLAZO_DIAS)).isoformat(),
        "vendedor": propio.id if propio else None,
        "items": [],
    }
    if request.method == "POST":
        items = _items(request)
        estado.update(
            cliente=_entero(request.POST.get("cliente")),
            forma_pago=request.POST.get("forma_pago"),
            vence=request.POST.get("vence") or estado["vence"],
            vendedor=_entero(request.POST.get("vendedor")),
            items=items,
        )
        cliente = Cliente.objects.filter(pk=estado["cliente"], activo=True).first()
        vendedor = vendedores.filter(pk=estado["vendedor"]).first() if estado["vendedor"] else None
        try:
            if cliente is None:
                raise ErrorNegocio("Elija el cliente.")
            venta = services.crear_venta(
                usuario, cliente, items, estado["forma_pago"], vence=_fecha(request.POST.get("vence")),
                vendedor=vendedor,
            )
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            return redirect(reverse("pedido", args=[venta.pk]) + "?nueva=1")
    return render(request, "core/venta.html", {
        "clientes": Cliente.objects.filter(activo=True),
        "vendedores": vendedores,
        "variantes": _variantes_json(),
        "estado": estado,
    })


@login_required
def ventas(request):
    q = request.GET.get("q", "").strip()
    lista = Venta.objects.select_related("cliente", "vendedor")
    if q:
        filtro = Q(cliente__nombre__icontains=q)
        if _entero(q) is not None:
            filtro |= Q(numero=_entero(q))
        lista = lista.filter(filtro)
    return render(request, "core/ventas.html", {"ventas": lista[:200], "q": q})


@login_required
def pedido(request, pk):
    venta = get_object_or_404(Venta.objects.select_related("cliente", "vendedor", "usuario"), pk=pk)
    items = list(venta.items.all())
    ganancia = None
    if request.user.es_completo and all(i.costo is not None for i in items):
        ganancia = sum(i.ganancia for i in items)
    return render(request, "core/pedido.html", {
        "venta": venta, "items": items, "ganancia": ganancia, "nueva": request.GET.get("nueva") == "1",
        "copias": ["CLIENTE", "FIRMADA POR EL CLIENTE", "OFICINA"],
    })


@completo
def venta_anular(request, pk):
    venta = get_object_or_404(Venta, pk=pk)
    if request.method == "POST":
        try:
            services.anular_venta(venta, request.user, request.POST.get("motivo"))
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"{venta} anulado. El stock fue devuelto.")
            return redirect("pedido", pk=venta.pk)
    return render(request, "core/anular.html", {"venta": venta})


# --- stock ----------------------------------------------------------------

@login_required
def entrada(request):
    usuario = request.user
    if request.method == "POST":
        variante = Variante.objects.filter(pk=_entero(request.POST.get("variante")), activo=True).first()
        proveedor = Proveedor.objects.filter(pk=_entero(request.POST.get("proveedor"))).first()
        cantidad = _entero(request.POST.get("cantidad"), 0)
        costo = _entero(request.POST.get("costo")) if usuario.es_completo else None
        try:
            if variante is None:
                raise ErrorNegocio("Elija el producto.")
            mov = services.registrar_entrada(usuario, variante, cantidad, proveedor=proveedor, costo=costo or None)
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(
                request, f"Entrada guardada: {cantidad} de {mov.variante.descripcion}. Stock ahora: {mov.stock_despues}."
            )
            return redirect("entrada")
    return render(request, "core/entrada.html", {
        "proveedores": Proveedor.objects.filter(activo=True),
        "variantes": _variantes_json(),
    })


@completo
def entradas_sin_costo(request):
    if request.method == "POST":
        mov = get_object_or_404(Movimiento, pk=_entero(request.POST.get("movimiento")), tipo=Movimiento.ENTRADA)
        proveedor = Proveedor.objects.filter(pk=_entero(request.POST.get("proveedor"))).first()
        try:
            services.cargar_costo(mov, _entero(request.POST.get("costo")), proveedor=proveedor)
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Costo guardado para {mov.variante.descripcion}.")
        return redirect("entradas_sin_costo")
    pendientes = Movimiento.objects.filter(tipo=Movimiento.ENTRADA, costo__isnull=True).select_related(
        "variante__producto", "proveedor", "usuario"
    )
    return render(request, "core/sin_costo.html", {
        "pendientes": pendientes, "proveedores": Proveedor.objects.filter(activo=True),
    })


@login_required
def material(request):
    estado = {"cliente": None, "items": []}
    if request.method == "POST":
        items = _items(request)
        estado.update(cliente=_entero(request.POST.get("cliente")), items=items)
        cliente = Cliente.objects.filter(pk=estado["cliente"], activo=True).first()
        try:
            if cliente is None:
                raise ErrorNegocio("Elija el cliente.")
            services.salida_material(request.user, cliente, items)
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Salida de material guardada para {cliente.nombre}.")
            return redirect("inicio")
    return render(request, "core/material.html", {
        "clientes": Cliente.objects.filter(activo=True),
        "variantes": _variantes_json(),
        "estado": estado,
    })


@login_required
def productos(request):
    q = request.GET.get("q", "").strip()
    lista = Variante.objects.select_related("producto")
    if not request.GET.get("inactivos"):
        lista = lista.filter(activo=True, producto__activo=True)
    for palabra in q.split():
        lista = lista.filter(
            Q(codigo__icontains=palabra) | Q(nombre__icontains=palabra) | Q(producto__nombre__icontains=palabra)
        )
    return render(request, "core/productos.html", {
        "variantes": lista, "q": q, "inactivos": bool(request.GET.get("inactivos")),
    })


@completo
def producto_nuevo(request):
    form = ProductoForm(request.POST or None, prefix="p")
    del form.fields["activo"]
    vform = VarianteNuevaForm(request.POST or None, prefix="v")
    if request.method == "POST" and form.is_valid() and vform.is_valid():
        with transaction.atomic():
            prod = form.save()
            _crear_variante(request.user, prod, vform)
        messages.success(request, f"Producto {prod.nombre} guardado.")
        return redirect("producto", pk=prod.pk)
    return render(request, "core/form.html", {
        "titulo": "Nuevo producto", "forms": [form, vform], "volver": reverse("productos"),
        "nota": "Si el producto tiene varias presentaciones (1 litro, 5 litros...), cargue la primera acá. "
                "Las demás se agregan después, desde la pantalla del producto.",
    })


def _crear_variante(usuario, prod, vform):
    variante = vform.save(commit=False)
    variante.producto = prod
    variante.save()
    inicial = vform.cleaned_data["stock_inicial"]
    if inicial:
        services.ajustar_stock(usuario, variante, inicial, "Stock inicial")
    return variante


@login_required
def producto(request, pk):
    prod = get_object_or_404(Producto, pk=pk)
    return render(request, "core/producto.html", {"producto": prod, "variantes": prod.variantes.all()})


@completo
def producto_editar(request, pk):
    prod = get_object_or_404(Producto, pk=pk)
    form = ProductoForm(request.POST or None, instance=prod)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Producto guardado.")
        return redirect("producto", pk=prod.pk)
    return render(request, "core/form.html", {
        "titulo": f"Cambiar {prod.nombre}", "forms": [form], "volver": reverse("producto", args=[prod.pk]),
    })


@completo
def variante_nueva(request, pk):
    prod = get_object_or_404(Producto, pk=pk)
    vform = VarianteNuevaForm(request.POST or None)
    if request.method == "POST" and vform.is_valid():
        with transaction.atomic():
            _crear_variante(request.user, prod, vform)
        messages.success(request, "Presentación guardada.")
        return redirect("producto", pk=prod.pk)
    return render(request, "core/form.html", {
        "titulo": f"Nueva presentación de {prod.nombre}", "forms": [vform],
        "volver": reverse("producto", args=[prod.pk]),
    })


@login_required
def variante(request, pk):
    var = get_object_or_404(Variante.objects.select_related("producto"), pk=pk)
    movimientos = var.movimientos.select_related("usuario", "venta", "proveedor", "cliente")[:300]
    return render(request, "core/variante.html", {"variante": var, "movimientos": movimientos})


@completo
def variante_editar(request, pk):
    var = get_object_or_404(Variante.objects.select_related("producto"), pk=pk)
    form = VarianteForm(request.POST or None, instance=var)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Datos guardados.")
        return redirect("variante", pk=var.pk)
    return render(request, "core/form.html", {
        "titulo": f"Cambiar {var.descripcion}", "forms": [form], "volver": reverse("variante", args=[var.pk]),
        "nota": "El stock no se cambia acá: use Entrada de mercadería o Ajustar stock.",
    })


@completo
def variante_ajustar(request, pk):
    var = get_object_or_404(Variante.objects.select_related("producto"), pk=pk)
    if request.method == "POST":
        contado = _entero(request.POST.get("stock"))
        try:
            if contado is None:
                raise ErrorNegocio("Escriba la cantidad contada.")
            services.ajustar_stock(request.user, var, contado, request.POST.get("motivo"))
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Stock ajustado a {contado}.")
            return redirect("variante", pk=var.pk)
    return render(request, "core/ajustar.html", {"variante": var})


# --- registros: clientes, proveedores, vendedores, usuarios -----------------

def _lista(request, modelo, titulo, nuevo, detalle, columnas, celdas, nota=""):
    q = request.GET.get("q", "").strip()
    objetos = modelo.objects.all()
    if q:
        objetos = objetos.filter(nombre__icontains=q)
    filas = [{"url": reverse(detalle, args=[o.pk]), "celdas": celdas(o), "inactivo": not _activo(o)} for o in objetos]
    return render(request, "core/lista.html", {
        "titulo": titulo, "nuevo": reverse(nuevo), "columnas": columnas, "filas": filas, "q": q, "nota": nota,
    })


def _activo(objeto):
    return getattr(objeto, "activo", getattr(objeto, "is_active", True))


def _formulario(request, modelo, clase, pk, titulo_nuevo, volver, **extra):
    objeto = get_object_or_404(modelo, pk=pk) if pk else None
    form = clase(request.POST or None, instance=objeto, **extra)
    if not objeto and "activo" in form.fields:
        del form.fields["activo"]
    if request.method == "POST" and form.is_valid():
        guardado = form.save()
        messages.success(request, f"{guardado} guardado.")
        siguiente = request.GET.get("next", "")
        if siguiente.startswith("/") and not siguiente.startswith("//"):
            separador = "&" if "?" in siguiente else "?"
            return redirect(f"{siguiente}{separador}cliente={guardado.pk}" if modelo is Cliente else siguiente)
        return redirect(volver)
    return render(request, "core/form.html", {
        "titulo": f"Cambiar {objeto}" if objeto else titulo_nuevo, "forms": [form],
        "volver": request.GET.get("next") if request.GET.get("next", "").startswith("/") else reverse(volver),
    })


@login_required
def clientes(request):
    detalle = "cliente" if request.user.es_completo else "cliente_editar"
    return _lista(request, Cliente, "Clientes", "cliente_nuevo", detalle, ["Nombre", "Teléfono", "Dirección"],
                  lambda c: [c.nombre, c.telefono, c.direccion])


@login_required
def cliente_form(request, pk=None):
    return _formulario(request, Cliente, ClienteForm, pk, "Nuevo cliente", "clientes")


@completo
def cliente(request, pk):
    cli = get_object_or_404(Cliente, pk=pk)
    meses = (
        Venta.objects.filter(cliente=cli, anulada=False).annotate(mes=TruncMonth("fecha")).values("mes")
        .annotate(total=Sum("total"), n=Count("id")).order_by("-mes")
    )
    return render(request, "core/persona.html", {
        "persona": cli, "datos": [("Teléfono", cli.telefono), ("Dirección", cli.direccion)], "titulo_historial": "Compras del cliente", "unidad": "pedidos",
        "anios": _por_anio(meses), "editar": reverse("cliente_editar", args=[cli.pk]), "volver": reverse("clientes"),
        "nota": "Totales con IVA. No incluye ventas anuladas.",
    })


@completo
def proveedores(request):
    return _lista(request, Proveedor, "Proveedores", "proveedor_nuevo", "proveedor",
                  ["Nombre", "Teléfono", "Dirección"], lambda p: [p.nombre, p.telefono, p.direccion])


@completo
def proveedor_form(request, pk=None):
    return _formulario(request, Proveedor, ProveedorForm, pk, "Nuevo proveedor", "proveedores")


@completo
def proveedor(request, pk):
    prov = get_object_or_404(Proveedor, pk=pk)
    meses = (
        Movimiento.objects.filter(proveedor=prov, tipo=Movimiento.ENTRADA, costo__isnull=False)
        .annotate(mes=TruncMonth("fecha")).values("mes")
        .annotate(total=Sum(F("cantidad") * F("costo")), n=Count("id")).order_by("-mes")
    )
    return render(request, "core/persona.html", {
        "persona": prov, "datos": [("Teléfono", prov.telefono), ("Dirección", prov.direccion)], "titulo_historial": "Compras a este proveedor", "unidad": "entradas",
        "anios": _por_anio(meses), "editar": reverse("proveedor_editar", args=[prov.pk]),
        "volver": reverse("proveedores"),
        "nota": "Totales con IVA. Solo cuenta las entradas que ya tienen el costo cargado.",
    })


@completo
def vendedores(request):
    return _lista(request, Vendedor, "Vendedores", "vendedor_nuevo", "vendedor_editar", ["Nombre", "Comisión"],
                  lambda v: [v.nombre, f"{fpct(v.comision_pct)} %"],
                  nota="La comisión se calcula sobre el total de cada venta, con IVA.")


@completo
def vendedor_form(request, pk=None):
    return _formulario(request, Vendedor, VendedorForm, pk, "Nuevo vendedor", "vendedores")


@solo_admin
def usuarios(request):
    filas = [
        {"url": reverse("usuario_editar", args=[u.pk]), "inactivo": not u.is_active,
         "celdas": [u.nombre, u.username, u.get_perfil_display()]}
        for u in Usuario.objects.order_by("first_name", "username")
    ]
    return render(request, "core/lista.html", {
        "titulo": "Usuarios", "nuevo": reverse("usuario_nuevo"), "columnas": ["Nombre", "Usuario", "Perfil"],
        "filas": filas, "sin_buscar": True,
        "nota": "Toque un usuario para cambiar su contraseña o su perfil.",
    })


@solo_admin
def usuario_form(request, pk=None):
    return _formulario(request, Usuario, UsuarioForm, pk, "Nuevo usuario", "usuarios",
                       es_uno_mismo=bool(pk) and pk == request.user.pk)


# --- cuentas a cobrar -------------------------------------------------------

@completo
def cobrar(request):
    hoy = timezone.localdate()
    services.generar_mensualidades()
    ver = request.GET.get("ver", "abiertas")
    abiertas = CuentaCobrar.objects.filter(cobrada_el__isnull=True)
    cobradas = CuentaCobrar.objects.filter(cobrada_el__isnull=False)
    ctx = {
        "ver": ver, "hoy": hoy,
        "vencido": abiertas.filter(vence__lt=hoy).aggregate(t=Sum("importe"))["t"] or 0,
        "por_vencer": abiertas.filter(vence__gte=hoy).aggregate(t=Sum("importe"))["t"] or 0,
        "cobrado_mes": cobradas.filter(cobrada_el__year=hoy.year, cobrada_el__month=hoy.month)
        .aggregate(t=Sum("importe"))["t"] or 0,
    }
    if ver == "clientes":
        ctx["clientes"] = (
            abiertas.values("cliente__nombre")
            .annotate(total=Sum("importe"), n=Count("id"), vencido=Sum("importe", filter=Q(vence__lt=hoy)))
            .order_by("cliente__nombre")
        )
    else:
        if ver == "vencidas":
            cuentas = abiertas.filter(vence__lt=hoy)
        elif ver == "cobradas":
            cuentas = cobradas.order_by("-cobrada_el", "-id")[:300]
        else:
            cuentas = abiertas
        ctx["cuentas"] = cuentas.select_related("cliente", "venta")
    return render(request, "core/cobrar.html", ctx)


@completo
def cobrar_cuenta(request, pk):
    cuenta = get_object_or_404(CuentaCobrar.objects.select_related("cliente"), pk=pk)
    if request.method == "POST":
        try:
            fecha = _fecha(request.POST.get("fecha"))
            if fecha is None:
                raise ErrorNegocio("Elija la fecha del cobro.")
            services.cobrar(cuenta, request.user, fecha)
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Cuenta de {cuenta.cliente.nombre} marcada como cobrada.")
            return redirect("cobrar")
    return render(request, "core/cobrar_cuenta.html", {"cuenta": cuenta, "hoy": timezone.localdate()})


@completo
@require_POST
def cobrar_deshacer(request, pk):
    cuenta = get_object_or_404(CuentaCobrar, pk=pk)
    services.deshacer_cobro(cuenta)
    messages.success(request, "Cobro deshecho. La cuenta volvió a quedar sin cobrar.")
    return redirect("cobrar")


# --- contratos de servicio ----------------------------------------------------

@completo
def contratos(request):
    services.generar_mensualidades()
    ver_todos = bool(request.GET.get("todos"))
    lista = Contrato.objects.select_related("cliente")
    if not ver_todos:
        lista = lista.filter(activo=True)
    q = request.GET.get("q", "").strip()
    if q:
        lista = lista.filter(Q(cliente__nombre__icontains=q) | Q(descripcion__icontains=q))
    activos = Contrato.objects.filter(activo=True).aggregate(t=Sum("valor"), n=Count("id"))
    return render(request, "core/contratos.html", {
        "contratos": lista, "q": q, "todos": ver_todos, "cantidad": activos["n"], "mensual": activos["t"] or 0,
    })


@completo
def contrato_form(request, pk=None):
    contrato = get_object_or_404(Contrato, pk=pk) if pk else None
    inicial = None if contrato else {"inicio": timezone.localdate().replace(day=1), "cliente": request.GET.get("cliente")}
    form = ContratoForm(request.POST or None, instance=contrato, initial=inicial)
    if request.method == "POST" and form.is_valid():
        guardado = form.save()
        services.generar_mensualidades()
        messages.success(request, "Contrato guardado.")
        return redirect("contrato", pk=guardado.pk)
    return render(request, "core/form.html", {
        "titulo": "Cambiar contrato" if contrato else "Nuevo contrato", "forms": [form],
        "volver": reverse("contrato", args=[pk]) if pk else reverse("contratos"),
        "nota": "Si cambia el valor, vale para los meses que todavía no se generaron. "
                "Las cuentas ya creadas no cambian." if contrato else "",
    })


@completo
def contrato(request, pk):
    con = get_object_or_404(Contrato.objects.select_related("cliente"), pk=pk)
    if request.method == "POST":
        services.terminar_contrato(con)
        messages.success(request, "Contrato terminado. Ya no va a generar cobros nuevos.")
        return redirect("contrato", pk=pk)
    return render(request, "core/contrato.html", {
        "contrato": con, "cuentas": con.cuentas.order_by("-periodo")[:36], "reajustes": con.reajustes.all(),
    })


def _decimal(texto):
    try:
        return Decimal(str(texto).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        return None


@completo
def reajuste(request):
    activos = list(Contrato.objects.filter(activo=True).select_related("cliente"))
    general = _decimal(request.GET.get("pct", "")) if request.GET.get("pct") else None
    if request.method == "POST":
        porcentajes, error = {}, None
        for con in activos:
            texto = request.POST.get(f"pct_{con.pk}", "").strip()
            if not texto:
                continue
            valor = _decimal(texto)
            if valor is None:
                error = f"El porcentaje de {con.cliente.nombre} no es un número."
                break
            porcentajes[con.pk] = valor
        try:
            if error:
                raise ErrorNegocio(error)
            cambiados = services.reajustar_contratos(request.user, porcentajes)
        except ErrorNegocio as e:
            messages.error(request, str(e))
        else:
            messages.success(request, f"Reajuste aplicado a {cambiados} contrato{'s' if cambiados != 1 else ''}.")
            return redirect("contratos")
    este_anio = timezone.localdate().year
    for con in activos:
        ultimo = con.reajustes.first()
        con.ultimo_reajuste = ultimo
        con.ya_reajustado = bool(ultimo and ultimo.fecha.year == este_anio)
    return render(request, "core/reajuste.html", {
        "contratos": activos, "general": fpct(general) if general is not None else "",
    })


# --- cuentas a pagar -----------------------------------------------------------

@completo
def pagar(request):
    hoy = timezone.localdate()
    ver = request.GET.get("ver", "abiertas")
    abiertas = CuentaPagar.objects.filter(pagada_el__isnull=True)
    pagadas = CuentaPagar.objects.filter(pagada_el__isnull=False)
    if ver == "vencidas":
        cuentas = abiertas.filter(vence__lt=hoy)
    elif ver == "pagadas":
        cuentas = pagadas.order_by("-pagada_el", "-id")[:300]
    else:
        cuentas = abiertas
    return render(request, "core/pagar.html", {
        "ver": ver, "hoy": hoy, "cuentas": cuentas.select_related("proveedor", "vehiculo"),
        "vencido": abiertas.filter(vence__lt=hoy).aggregate(t=Sum("importe"))["t"] or 0,
        "por_vencer": abiertas.filter(vence__gte=hoy).aggregate(t=Sum("importe"))["t"] or 0,
        "pagado_mes": pagadas.filter(pagada_el__year=hoy.year, pagada_el__month=hoy.month)
        .aggregate(t=Sum("importe"))["t"] or 0,
    })


@completo
def pagar_form(request, pk=None):
    cuenta = get_object_or_404(CuentaPagar, pk=pk) if pk else None
    hoy = timezone.localdate()
    inicial = None if cuenta else {
        "fecha": hoy, "vence": hoy, "vehiculo": request.GET.get("vehiculo"), "categoria": request.GET.get("categoria"),
    }
    form = CuentaPagarForm(request.POST or None, instance=cuenta, initial=inicial)
    if request.method == "POST" and form.is_valid():
        nueva = form.save(commit=False)
        if not cuenta:
            nueva.usuario = request.user
        nueva.save()
        if request.POST.get("ya_pagada") and not nueva.pagada_el:
            services.pagar(nueva, request.user, min(nueva.fecha, hoy))
        messages.success(request, "Cuenta guardada.")
        if request.GET.get("vehiculo") and nueva.vehiculo_id:
            return redirect("vehiculo", pk=nueva.vehiculo_id)
        return redirect("pagar")
    return render(request, "core/form.html", {
        "titulo": "Cambiar cuenta a pagar" if cuenta else "Nueva cuenta a pagar", "forms": [form],
        "volver": reverse("pagar"), "casilla": None if cuenta else ("ya_pagada", "Ya está pagada"),
    })


@completo
def pagar_cuenta(request, pk):
    cuenta = get_object_or_404(CuentaPagar.objects.select_related("proveedor", "vehiculo"), pk=pk)
    if request.method == "POST":
        try:
            fecha = _fecha(request.POST.get("fecha"))
            if fecha is None:
                raise ErrorNegocio("Elija la fecha del pago.")
            services.pagar(cuenta, request.user, fecha)
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, "Cuenta marcada como pagada.")
            return redirect("pagar")
    return render(request, "core/pagar_cuenta.html", {"cuenta": cuenta, "hoy": timezone.localdate()})


@completo
@require_POST
def pagar_deshacer(request, pk):
    services.deshacer_pago(get_object_or_404(CuentaPagar, pk=pk))
    messages.success(request, "Pago deshecho. La cuenta volvió a quedar sin pagar.")
    return redirect("pagar")


# --- vehículos -----------------------------------------------------------------

@completo
def vehiculos(request):
    return _lista(request, Vehiculo, "Vehículos", "vehiculo_nuevo", "vehiculo", ["Vehículo", "Chapa"],
                  lambda v: [v.nombre, v.chapa],
                  nota="Los gastos de combustible y mantenimiento se cargan en Cuentas a pagar, eligiendo el vehículo.")


@completo
def vehiculo_form(request, pk=None):
    return _formulario(request, Vehiculo, VehiculoForm, pk, "Nuevo vehículo", "vehiculos")


@completo
def vehiculo(request, pk):
    veh = get_object_or_404(Vehiculo, pk=pk)
    meses = (
        CuentaPagar.objects.filter(vehiculo=veh).annotate(mes=TruncMonth("fecha")).values("mes")
        .annotate(total=Sum("importe"), n=Count("id")).order_by("-mes")
    )
    return render(request, "core/vehiculo.html", {
        "vehiculo": veh, "r": services.consumo_vehiculo(veh), "anios": _por_anio(meses),
    })


@completo
def vehiculo_combustible(request, pk):
    veh = get_object_or_404(Vehiculo, pk=pk)
    hoy = timezone.localdate()
    form = CombustibleForm(request.POST or None, vehiculo=veh, initial={"fecha": hoy})
    if request.method == "POST" and form.is_valid():
        carga = form.save(commit=False)
        carga.categoria, carga.vehiculo, carga.usuario, carga.vence = CuentaPagar.COMBUSTIBLE, veh, request.user, carga.fecha
        carga.save()
        if not request.POST.get("a_credito"):
            services.pagar(carga, request.user, min(carga.fecha, hoy))
        messages.success(request, "Carga de combustible guardada.")
        return redirect("vehiculo", pk=veh.pk)
    anterior = services.km_anterior(veh)
    return render(request, "core/form.html", {
        "titulo": f"Cargar combustible: {veh.nombre}", "forms": [form], "volver": reverse("vehiculo", args=[veh.pk]),
        "nota": (f"Kilometraje anterior: {miles(anterior)} km." if anterior else
                 "Es la primera carga de este vehículo. El consumo se calcula a partir de la segunda."),
        "casilla": ("a_credito", "Todavía no se pagó (queda en Cuentas a pagar)"),
    })


# --- comisiones ----------------------------------------------------------------

def _periodo(request, con_mes=True):
    hoy = timezone.localdate()
    anio = _entero(request.GET.get("anio"), hoy.year)
    mes = _entero(request.GET.get("mes"), hoy.month)
    if not 2000 <= anio <= 2100:
        anio = hoy.year
    if not 1 <= mes <= 12:
        mes = hoy.month
    return {
        "anio": anio, "mes": mes, "con_mes": con_mes, "nombre_mes": services.MESES[mes - 1],
        "anios": range(hoy.year, hoy.year - 6, -1),
        "meses": [(i + 1, nombre.capitalize()) for i, nombre in enumerate(services.MESES)],
    }


@completo
def comisiones(request):
    per = _periodo(request)
    del_mes = {
        f["vendedor"]: f for f in Venta.objects.filter(
            anulada=False, vendedor__isnull=False, fecha__year=per["anio"], fecha__month=per["mes"]
        ).order_by().values("vendedor").annotate(n=Count("id"), vendido=Sum("total"), comision=Sum("comision"))
    }
    pendientes = {
        f["vendedor"]: f["t"] for f in services.comisiones_pendientes().order_by().values("vendedor").annotate(t=Sum("comision"))
    }
    filas = []
    for v in Vendedor.objects.all():
        m = del_mes.get(v.pk, {})
        if not (v.activo or m or pendientes.get(v.pk)):
            continue
        filas.append({"vendedor": v, "n": m.get("n", 0), "vendido": m.get("vendido") or 0,
                      "comision": m.get("comision") or 0, "pendiente": pendientes.get(v.pk, 0)})
    return render(request, "core/comisiones.html", {
        "per": per, "filas": filas, "total_pendiente": sum(f["pendiente"] for f in filas),
    })


@completo
def comisiones_pagar(request, pk):
    vendedor = get_object_or_404(Vendedor, pk=pk)
    ventas_pend = services.comisiones_pendientes(vendedor).select_related("cliente").order_by("numero")
    if request.method == "POST":
        try:
            fecha = _fecha(request.POST.get("fecha"))
            if fecha is None:
                raise ErrorNegocio("Elija la fecha del pago.")
            cantidad = services.pagar_comisiones(vendedor, fecha)
        except ErrorNegocio as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Comisiones de {vendedor.nombre} marcadas como pagadas ({cantidad} venta{'s' if cantidad != 1 else ''}).")
            return redirect("comisiones")
    return render(request, "core/comisiones_pagar.html", {
        "vendedor": vendedor, "ventas": ventas_pend, "total": sum(v.comision for v in ventas_pend),
        "hoy": timezone.localdate(),
    })


# --- informes ------------------------------------------------------------------

INFORMES = [
    ("ventas", "Ventas, ganancia e IVA", "Por mes y por año"),
    ("clientes", "Compras por cliente", "Por mes y por año"),
    ("proveedores", "Compras por proveedor", "Por mes y por año"),
    ("material", "Material entregado a clientes", "Cantidad y costo"),
    ("vehiculos", "Gastos por vehículo", "Combustible y mantenimiento"),
    ("cuentas", "Cuentas a cobrar y a pagar", "Resumen de hoy"),
    ("stock", "Stock actual", "Con el valor a precio de costo"),
]


@completo
def informes(request):
    return render(request, "core/informes.html", {"informes": INFORMES})


def _informe(request, titulo, per, tablas):
    return render(request, "core/informe.html", {"titulo": titulo, "per": per, "tablas": tablas})


def _tabla(columnas, filas, total=None, titulo="", nota=""):
    return {"columnas": columnas, "filas": filas, "total": total, "titulo": titulo, "nota": nota}


@completo
def informe_ventas(request):
    per = _periodo(request, con_mes=False)
    datos = [{"n": 0, "total": 0, "sub": 0, "gan": 0, "sin_costo": 0} for _ in range(12)]
    ventas_anio = Venta.objects.filter(anulada=False, fecha__year=per["anio"])
    for v in ventas_anio:
        d = datos[timezone.localtime(v.fecha).month - 1]
        d["n"] += 1
        d["total"] += v.total
        d["sub"] += v.subtotal
    for item in VentaItem.objects.filter(venta__in=ventas_anio).select_related("venta"):
        d = datos[timezone.localtime(item.venta.fecha).month - 1]
        if item.costo is None:
            d["sin_costo"] += 1
        else:
            d["gan"] += item.ganancia
    filas, suma = [], {"n": 0, "total": 0, "sub": 0, "gan": 0, "sin_costo": 0}
    for i, d in enumerate(datos):
        for k in suma:
            suma[k] += d[k]
        filas.append([services.MESES[i].capitalize(), d["n"], miles(d["sub"]), miles(d["total"] - d["sub"]),
                      miles(d["total"]), miles(d["gan"]) + (" *" if d["sin_costo"] else "")])
    total = [f"Año {per['anio']}", suma["n"], miles(suma["sub"]), miles(suma["total"] - suma["sub"]),
             miles(suma["total"]), miles(suma["gan"]) + (" *" if suma["sin_costo"] else "")]
    nota = "Ganancia = precio sin IVA menos costo sin IVA, por la cantidad. No incluye ventas anuladas."
    if suma["sin_costo"]:
        nota += " * Hay productos vendidos sin costo cargado: su ganancia no está sumada."
    tablas = [_tabla(["Mes", "Pedidos", "Ventas sin IVA", "IVA 10%", "Total con IVA", "Ganancia"], filas, total,
                     titulo="Ventas de productos", nota=nota)]

    contratos_mes = [{"n": 0, "total": 0} for _ in range(12)]
    for c in CuentaCobrar.objects.filter(contrato__isnull=False, periodo__year=per["anio"]):
        contratos_mes[c.periodo.month - 1]["n"] += 1
        contratos_mes[c.periodo.month - 1]["total"] += c.importe
    filas_c, n_c, t_c = [], 0, 0
    for i, d in enumerate(contratos_mes):
        sub = sin_iva(d["total"])
        n_c, t_c = n_c + d["n"], t_c + d["total"]
        filas_c.append([services.MESES[i].capitalize(), d["n"], miles(sub), miles(d["total"] - sub), miles(d["total"])])
    tablas.append(_tabla(
        ["Mes del servicio", "Contratos", "Valor sin IVA", "IVA 10%", "Total con IVA"], filas_c,
        [f"Año {per['anio']}", n_c, miles(sin_iva(t_c)), miles(t_c - sin_iva(t_c)), miles(t_c)],
        titulo="Contratos de servicio", nota="Mensualidades generadas por los contratos, cobradas o no.",
    ))
    return _informe(request, "Ventas, ganancia e IVA", per, tablas)


def _mes_y_anio(per, consulta, clave, valor):
    """Suma `valor` por `clave`, para el mes elegido y para todo el año."""
    consulta = consulta.order_by()  # sin el orden por defecto, que rompería el agrupado
    del_anio = dict(consulta.values_list(clave).annotate(t=Sum(valor)))
    del_mes = dict(consulta.filter(fecha__month=per["mes"]).values_list(clave).annotate(t=Sum(valor)))
    filas = sorted(del_anio.items(), key=lambda par: -(par[1] or 0))
    return [[nombre, miles(del_mes.get(nombre) or 0), miles(total or 0)] for nombre, total in filas], [
        "Total", miles(sum(v or 0 for v in del_mes.values())), miles(sum(v or 0 for v in del_anio.values()))
    ]


@completo
def informe_clientes(request):
    per = _periodo(request)
    filas, total = _mes_y_anio(per, Venta.objects.filter(anulada=False, fecha__year=per["anio"]),
                               "cliente__nombre", "total")
    return _informe(request, "Compras por cliente", per, [_tabla(
        ["Cliente", f"{per['nombre_mes'].capitalize()}", f"Año {per['anio']}"], filas, total,
        nota="Ventas de productos, con IVA. No incluye ventas anuladas ni contratos.")])


@completo
def informe_proveedores(request):
    per = _periodo(request)
    entradas = Movimiento.objects.filter(
        tipo=Movimiento.ENTRADA, costo__isnull=False, proveedor__isnull=False, fecha__year=per["anio"]
    )
    filas, total = _mes_y_anio(per, entradas, "proveedor__nombre", F("cantidad") * F("costo"))
    return _informe(request, "Compras por proveedor", per, [_tabla(
        ["Proveedor", f"{per['nombre_mes'].capitalize()}", f"Año {per['anio']}"], filas, total,
        nota="Entradas de mercadería con costo y proveedor cargados, con IVA.")])


@completo
def informe_material(request):
    per = _periodo(request)
    acumulado = defaultdict(lambda: [0, 0, 0, 0])  # cantidad mes, costo mes, cantidad año, costo año
    falta_costo = False
    salidas = Movimiento.objects.filter(tipo=Movimiento.MATERIAL, fecha__year=per["anio"]).select_related(
        "cliente", "variante__producto"
    )
    for m in salidas:
        a = acumulado[(m.cliente.nombre, m.variante.descripcion)]
        cantidad, costo = -m.cantidad, -m.cantidad * (m.costo or 0)
        falta_costo = falta_costo or m.costo is None
        a[2] += cantidad
        a[3] += costo
        if timezone.localtime(m.fecha).month == per["mes"]:
            a[0] += cantidad
            a[1] += costo
    filas = [[f"{cliente} · {producto}", a[0], miles(a[1]), a[2], miles(a[3])]
             for (cliente, producto), a in sorted(acumulado.items())]
    total = ["Total", sum(a[0] for a in acumulado.values()), miles(sum(a[1] for a in acumulado.values())),
             sum(a[2] for a in acumulado.values()), miles(sum(a[3] for a in acumulado.values()))]
    mes = per["nombre_mes"].capitalize()
    nota = "Material incluido en el contrato (no cobrado). Costo con IVA, el que tenía el producto el día de la salida."
    if falta_costo:
        nota += " Hay salidas de productos sin costo cargado: cuentan como cero."
    return _informe(request, "Material entregado a clientes", per, [_tabla(
        ["Cliente y producto", f"Cantidad {mes}", f"Costo {mes}", f"Cantidad {per['anio']}", f"Costo {per['anio']}"],
        filas, total, nota=nota)])


@completo
def informe_vehiculos(request):
    per = _periodo(request)
    acumulado = defaultdict(lambda: [0, 0, 0, 0])  # combustible mes, mantenimiento mes, combustible año, mant. año
    for g in CuentaPagar.objects.filter(vehiculo__isnull=False, fecha__year=per["anio"]).select_related("vehiculo"):
        a = acumulado[str(g.vehiculo)]
        columna = 0 if g.categoria == CuentaPagar.COMBUSTIBLE else 1
        a[2 + columna] += g.importe
        if g.fecha.month == per["mes"]:
            a[columna] += g.importe
    consumos = {str(v): services.consumo_vehiculo(v) for v in Vehiculo.objects.all()}

    def extra(nombre):
        r = consumos.get(nombre, {})
        return [f"{r['km_por_litro']:.1f}".replace(".", ",") if r.get("km_por_litro") else "—",
                miles(r["costo_km_total"]) if r.get("costo_km_total") is not None else "—"]

    filas = [[nombre] + [miles(x) for x in a] + [miles(a[2] + a[3])] + extra(nombre)
             for nombre, a in sorted(acumulado.items())]
    sumas = [sum(a[i] for a in acumulado.values()) for i in range(4)]
    mes = per["nombre_mes"].capitalize()
    return _informe(request, "Gastos por vehículo", per, [_tabla(
        ["Vehículo", f"Combustible {mes}", f"Mantenimiento y aceite {mes}", f"Combustible {per['anio']}",
         f"Mantenimiento y aceite {per['anio']}", f"Total {per['anio']}", "Km por litro", "Gs. por km"],
        filas, ["Total"] + [miles(x) for x in sumas] + [miles(sumas[2] + sumas[3]), "", ""],
        nota="Gastos por la fecha del gasto. Km por litro y Gs. por km (combustible, mantenimiento y aceite) "
             "se calculan con todas las cargas del vehículo, no solo las de este período.")])


@completo
def informe_cuentas(request):
    hoy = timezone.localdate()
    services.generar_mensualidades()

    def resumen(modelo, campo_pago):
        abiertas = modelo.objects.filter(**{f"{campo_pago}__isnull": True})
        hechas = modelo.objects.filter(**{f"{campo_pago}__year": hoy.year, f"{campo_pago}__month": hoy.month})
        suma = lambda qs: qs.aggregate(t=Sum("importe"))["t"] or 0  # noqa: E731
        return suma(abiertas.filter(vence__lt=hoy)), suma(abiertas.filter(vence__gte=hoy)), suma(hechas)

    c_venc, c_por, c_mes = resumen(CuentaCobrar, "cobrada_el")
    p_venc, p_por, p_mes = resumen(CuentaPagar, "pagada_el")
    mes = services.MESES[hoy.month - 1]
    filas = [
        ["Vencido", miles(c_venc), miles(p_venc)],
        ["Por vencer", miles(c_por), miles(p_por)],
        [f"Cobrado / pagado en {mes}", miles(c_mes), miles(p_mes)],
    ]
    total = ["Total pendiente", miles(c_venc + c_por), miles(p_venc + p_por)]
    return _informe(request, "Cuentas a cobrar y a pagar", None, [_tabla(
        ["", "A cobrar", "A pagar"], filas, total,
        nota=f"Situación de hoy, en guaraníes con IVA. Diferencia entre lo que falta cobrar y lo que falta pagar: "
             f"{fgs(c_venc + c_por - p_venc - p_por)}.")])


@completo
def informe_stock(request):
    variantes_activas = Variante.objects.filter(activo=True, producto__activo=True).select_related("producto")
    filas, valor_total, falta = [], 0, 0
    for v in variantes_activas:
        valor = v.stock * v.costo if v.costo is not None else None
        valor_total += valor or 0
        falta += v.costo is None and v.stock > 0
        filas.append([f"{v.descripcion} · {v.codigo}", v.stock, miles(v.costo) if v.costo is not None else "Falta cargar",
                      miles(valor) if valor is not None else "—"])
    nota = "Costo de la última compra, con IVA."
    if falta:
        nota += f" Hay {falta} producto{'s' if falta != 1 else ''} con stock y sin costo cargado: no suman al valor."
    return _informe(request, "Stock actual", None, [_tabla(
        ["Producto", "Stock", "Costo", "Valor"], filas, ["Total", sum(v.stock for v in variantes_activas), "", miles(valor_total)],
        nota=nota)])


# --- importar planillas ----------------------------------------------------------

@completo
def importar(request):
    resultado, errores, tipo = None, [], request.POST.get("tipo")
    if request.method == "POST" and tipo in (planillas.PRODUCTOS, planillas.CONTRATOS):
        form = PlanillaForm(request.POST, request.FILES)
        if form.is_valid():
            funcion = planillas.importar_productos if tipo == planillas.PRODUCTOS else planillas.importar_contratos
            try:
                resultado = funcion(form.cleaned_data["archivo"], request.user)
            except planillas.ErrorPlanilla as error:
                errores = error.errores
            except ErrorNegocio as error:
                errores = [str(error)]
            else:
                services.generar_mensualidades()
        else:
            errores = ["Elija el archivo de la planilla."]
    return render(request, "core/importar.html", {"resultado": resultado, "errores": errores, "tipo": tipo})


@completo
def importar_modelo(request, tipo):
    if tipo not in planillas.COLUMNAS:
        return redirect("importar")
    respuesta = HttpResponse(
        planillas.modelo(tipo), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    respuesta["Content-Disposition"] = f'attachment; filename="modelo-{tipo}.xlsx"'
    return respuesta


# --- copia de seguridad ---------------------------------------------------------

@solo_admin
def copia(request):
    """El administrador baja una copia de la base para guardarla fuera del servidor."""
    if request.method == "POST":
        temporal = tempfile.NamedTemporaryFile(suffix=".sqlite3.gz")
        respaldos.copia_comprimida(temporal.name)
        nombre = f"educhi-{timezone.localtime():%Y-%m-%d-%H%M}.sqlite3.gz"
        return FileResponse(open(temporal.name, "rb"), as_attachment=True, filename=nombre)
    ultima = respaldos.ultima()
    return render(request, "core/copia.html", {
        "ultima": datetime.fromtimestamp(ultima.stat().st_mtime, tz=timezone.get_current_timezone()) if ultima else None,
        "externo": externo.situacion(),
    })
