"""Importación de productos y contratos desde una planilla (Excel .xlsx o .csv).

Regla: o entra toda la planilla o no entra nada. Si alguna fila tiene un error,
se muestran todos los errores y no se guarda ninguna fila.
"""
import csv
import io
import unicodedata

from django.db import transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from . import services
from .models import Cliente, Contrato, Producto, Variante

PRODUCTOS = "productos"
CONTRATOS = "contratos"

# columna interna -> (título en la planilla, ejemplo)
COLUMNAS = {
    PRODUCTOS: [
        ("producto", "Producto", "Detergente neutro"),
        ("presentacion", "Presentación", "5 litros"),
        ("codigo", "Código", "DET-5L"),
        ("lugar", "Lugar", "A-1"),
        ("costo", "Costo con IVA", 55000),
        ("precio", "Precio de venta con IVA", 82500),
        ("minimo", "Precio mínimo con IVA", 74800),
        ("maximo", "Precio máximo con IVA", 93500),
        ("stock", "Stock", 12),
    ],
    CONTRATOS: [
        ("cliente", "Cliente", "Colegio San Roque"),
        ("telefono", "Teléfono", "(021) 555 0178"),
        ("direccion", "Dirección", "Calle Palma 456, Asunción"),
        ("servicio", "Servicio", "Limpieza diaria"),
        ("valor", "Valor mensual sin IVA", 1000000),
        ("dia", "Día de vencimiento", 10),
    ],
}
OBLIGATORIAS = {
    PRODUCTOS: ["producto", "codigo", "precio", "minimo", "maximo"],
    CONTRATOS: ["cliente", "servicio", "valor"],
}


class ErrorPlanilla(Exception):
    def __init__(self, errores):
        super().__init__("; ".join(errores))
        self.errores = errores


def _clave(texto):
    texto = unicodedata.normalize("NFD", str(texto or "").strip().lower())
    return "".join(c for c in texto if c.isalnum())


def modelo(tipo):
    """Planilla modelo, con los títulos y una fila de ejemplo."""
    libro = Workbook()
    hoja = libro.active
    hoja.title = tipo.capitalize()
    hoja.append([titulo for _, titulo, _ in COLUMNAS[tipo]])
    hoja.append([ejemplo for _, _, ejemplo in COLUMNAS[tipo]])
    for columna in hoja.columns:
        hoja.column_dimensions[columna[0].column_letter].width = 26
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


def _filas(archivo):
    nombre = (archivo.name or "").lower()
    datos = archivo.read()
    if nombre.endswith(".csv"):
        texto = datos.decode("utf-8-sig", errors="replace")
        separador = ";" if texto.split("\n", 1)[0].count(";") > texto.split("\n", 1)[0].count(",") else ","
        return list(csv.reader(io.StringIO(texto), delimiter=separador))
    if nombre.endswith(".xlsx"):
        try:
            hoja = load_workbook(io.BytesIO(datos), read_only=True, data_only=True).worksheets[0]
        except Exception:
            raise ErrorPlanilla(["No se pudo abrir el archivo. Guárdelo como Excel (.xlsx) y pruebe de nuevo."])
        return [list(fila) for fila in hoja.iter_rows(values_only=True)]
    raise ErrorPlanilla(["El archivo tiene que ser Excel (.xlsx) o .csv."])


def _leer(archivo, tipo):
    """Devuelve [(número de fila, {columna: valor})], sin las filas vacías ni la de ejemplo."""
    filas = _filas(archivo)
    if not filas:
        raise ErrorPlanilla(["La planilla está vacía."])
    conocidas = {_clave(titulo): interna for interna, titulo, _ in COLUMNAS[tipo]}
    conocidas.update({_clave(interna): interna for interna, _, _ in COLUMNAS[tipo]})
    posiciones = {conocidas[_clave(t)]: i for i, t in enumerate(filas[0]) if _clave(t) in conocidas}
    faltan = [titulo for interna, titulo, _ in COLUMNAS[tipo] if interna in OBLIGATORIAS[tipo] and interna not in posiciones]
    if faltan:
        raise ErrorPlanilla(["Faltan columnas en la primera fila: " + ", ".join(faltan) + ". Use la planilla modelo."])
    registros = []
    for numero, fila in enumerate(filas[1:], start=2):
        registro = {
            interna: (fila[i] if i < len(fila) and fila[i] is not None else "")
            for interna, i in posiciones.items()
        }
        registro = {k: v.strip() if isinstance(v, str) else v for k, v in registro.items()}
        if any(v != "" for v in registro.values()):
            registros.append((numero, registro))
    if not registros:
        raise ErrorPlanilla(["La planilla no tiene filas con datos."])
    return registros


def _entero(valor):
    """Número entero de una celda: acepta 82500, 82500.0 y '82.500'. None si está vacía."""
    if valor == "" or valor is None:
        return None
    if isinstance(valor, bool):
        raise ValueError
    if isinstance(valor, (int, float)):
        if int(valor) != valor:
            raise ValueError
        return int(valor)
    texto = str(valor).replace("Gs.", "").replace(".", "").replace(" ", "")
    if texto.endswith(",00"):
        texto = texto[:-3]
    return int(texto)


def _numeros(registro, campos, numero, errores):
    valores = {}
    for campo, titulo, obligatorio in campos:
        try:
            valor = _entero(registro.get(campo, ""))
        except ValueError:
            errores.append(f"Fila {numero}: \"{titulo}\" tiene que ser un número entero, sin decimales.")
            valor = None
        else:
            if valor is None and obligatorio:
                errores.append(f"Fila {numero}: falta \"{titulo}\".")
            elif valor is not None and valor < 0:
                errores.append(f"Fila {numero}: \"{titulo}\" no puede ser negativo.")
        valores[campo] = valor
    return valores


def importar_productos(archivo, usuario):
    registros = _leer(archivo, PRODUCTOS)
    errores, nuevas, ya_estaban, vistos = [], [], 0, set()
    existentes = {c.upper() for c in Variante.objects.values_list("codigo", flat=True)}
    for numero, r in registros:
        antes = len(errores)
        nombre, codigo = str(r.get("producto", "")).strip(), str(r.get("codigo", "")).strip().upper()
        if not nombre:
            errores.append(f"Fila {numero}: falta el nombre del producto.")
        if not codigo:
            errores.append(f"Fila {numero}: falta el código.")
        elif codigo in vistos:
            errores.append(f"Fila {numero}: el código {codigo} está repetido en la planilla.")
        vistos.add(codigo)
        n = _numeros(r, [("costo", "Costo", False), ("precio", "Precio de venta", True), ("minimo", "Precio mínimo", True),
                         ("maximo", "Precio máximo", True), ("stock", "Stock", False)], numero, errores)
        if None not in (n["precio"], n["minimo"], n["maximo"]):
            if n["minimo"] > n["precio"]:
                errores.append(f"Fila {numero}: el precio mínimo es mayor que el precio de venta.")
            if n["maximo"] < n["precio"]:
                errores.append(f"Fila {numero}: el precio máximo es menor que el precio de venta.")
        if len(errores) > antes:
            continue
        if codigo in existentes:
            ya_estaban += 1
            continue
        nuevas.append((nombre, str(r.get("presentacion", "")).strip(), codigo, str(r.get("lugar", "")).strip(), n))
    if errores:
        raise ErrorPlanilla(errores)
    with transaction.atomic():
        productos = {_clave(p.nombre): p for p in Producto.objects.all()}
        for nombre, presentacion, codigo, lugar, n in nuevas:
            producto = productos.get(_clave(nombre))
            if producto is None:
                producto = productos[_clave(nombre)] = Producto.objects.create(nombre=nombre, ubicacion=lugar)
            variante = Variante.objects.create(
                producto=producto, nombre=presentacion, codigo=codigo, costo=n["costo"] or None,
                precio=n["precio"], precio_min=n["minimo"], precio_max=n["maximo"],
            )
            if n["stock"]:
                services.ajustar_stock(usuario, variante, n["stock"], "Stock inicial (planilla)")
    return {"nuevos": len(nuevas), "ya_estaban": ya_estaban}


def importar_contratos(archivo, usuario):
    registros = _leer(archivo, CONTRATOS)
    errores, nuevos, ya_estaban = [], [], 0
    existentes = {(_clave(c.cliente.nombre), _clave(c.descripcion))
                  for c in Contrato.objects.filter(activo=True).select_related("cliente")}
    for numero, r in registros:
        antes = len(errores)
        cliente, servicio = str(r.get("cliente", "")).strip(), str(r.get("servicio", "")).strip()
        if not cliente:
            errores.append(f"Fila {numero}: falta el nombre del cliente.")
        if not servicio:
            errores.append(f"Fila {numero}: falta el servicio.")
        n = _numeros(r, [("valor", "Valor mensual", True), ("dia", "Día de vencimiento", False)], numero, errores)
        if n["valor"] == 0:
            errores.append(f"Fila {numero}: el valor mensual no puede ser cero.")
        dia = n["dia"] if n["dia"] is not None else 10
        if not 1 <= dia <= 31:
            errores.append(f"Fila {numero}: el día de vencimiento tiene que estar entre 1 y 31.")
        if len(errores) > antes:
            continue
        if (_clave(cliente), _clave(servicio)) in existentes:
            ya_estaban += 1
            continue
        existentes.add((_clave(cliente), _clave(servicio)))
        nuevos.append((cliente, str(r.get("telefono", "")).strip(), str(r.get("direccion", "")).strip(),
                       servicio, n["valor"], dia))
    if errores:
        raise ErrorPlanilla(errores)
    clientes_nuevos = 0
    with transaction.atomic():
        clientes = {_clave(c.nombre): c for c in Cliente.objects.all()}
        for nombre, telefono, direccion, servicio, valor, dia in nuevos:
            cliente = clientes.get(_clave(nombre))
            if cliente is None:
                cliente = clientes[_clave(nombre)] = Cliente.objects.create(
                    nombre=nombre, telefono=telefono, direccion=direccion
                )
                clientes_nuevos += 1
            Contrato.objects.create(
                cliente=cliente, descripcion=servicio, valor=valor, dia_vencimiento=dia,
                inicio=timezone.localdate().replace(day=1),
            )
    return {"nuevos": len(nuevos), "ya_estaban": ya_estaban, "clientes_nuevos": clientes_nuevos}
