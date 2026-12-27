import json
from datetime import date, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import services
from .forms import (
    ClienteForm, ProductoForm, ProveedorForm, UsuarioForm, VarianteForm, VarianteNuevaForm, VendedorForm,
)
from .models import Cliente, CuentaCobrar, Movimiento, Producto, Proveedor, Usuario, Variante, Vendedor, Venta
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
        de_hoy = Venta.objects.filter(anulada=False, fecha__date=hoy).aggregate(t=Sum("total"), n=Count("id"))
        vencidas = CuentaCobrar.objects.filter(cobrada_el__isnull=True, vence__lt=hoy).aggregate(
            t=Sum("importe"), n=Count("id")
        )
        ctx.update(
            ventas_hoy=de_hoy["t"] or 0, pedidos_hoy=de_hoy["n"],
            vencido=vencidas["t"] or 0, vencidas=vencidas["n"],
            sin_costo=Movimiento.objects.filter(tipo=Movimiento.ENTRADA, costo__isnull=True).count(),
        )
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
        "persona": cli, "titulo_historial": "Compras del cliente", "unidad": "pedidos",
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
        "persona": prov, "titulo_historial": "Compras a este proveedor", "unidad": "entradas",
        "anios": _por_anio(meses), "editar": reverse("proveedor_editar", args=[prov.pk]),
        "volver": reverse("proveedores"),
        "nota": "Totales con IVA. Solo cuenta las entradas que ya tienen el costo cargado.",
    })


@completo
def vendedores(request):
    from .templatetags.educhi import pct
    return _lista(request, Vendedor, "Vendedores", "vendedor_nuevo", "vendedor_editar", ["Nombre", "Comisión"],
                  lambda v: [v.nombre, f"{pct(v.comision_pct)} %"],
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
