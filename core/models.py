"""Modelos de Gestión Educhi.

Dinero: siempre en guaraníes enteros. Los precios de venta, mínimo y máximo
y el costo se guardan CON IVA, que es como se ven y se cargan en pantalla.
El valor sin IVA se calcula a partir del total (total / 1,1).
"""
from decimal import Decimal

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone

IVA = Decimal("0.10")


def sin_iva(monto):
    """Valor sin IVA de un monto con IVA, redondeado al guaraní."""
    return (int(monto) * 10 + 5) // 11


class Usuario(AbstractUser):
    ADMIN = "admin"
    COMPLETO = "completo"
    RESTRINGIDO = "restringido"
    PERFILES = [
        (ADMIN, "Administrador"),
        (COMPLETO, "Completo"),
        (RESTRINGIDO, "Restringido (no ve costos)"),
    ]
    perfil = models.CharField("perfil", max_length=12, choices=PERFILES, default=RESTRINGIDO)

    @property
    def es_admin(self):
        return self.perfil == self.ADMIN

    @property
    def es_completo(self):
        return self.perfil in (self.ADMIN, self.COMPLETO)

    @property
    def nombre(self):
        return self.first_name or self.username

    def __str__(self):
        return self.nombre


class Persona(models.Model):
    nombre = models.CharField("nombre", max_length=120)
    telefono = models.CharField("teléfono", max_length=60, blank=True)
    direccion = models.CharField("dirección", max_length=200, blank=True)
    activo = models.BooleanField("activo", default=True)

    class Meta:
        abstract = True
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Cliente(Persona):
    pass


class Proveedor(Persona):
    pass


class Vendedor(models.Model):
    nombre = models.CharField("nombre", max_length=120)
    comision_pct = models.DecimalField("comisión (%)", max_digits=5, decimal_places=2, default=0)
    usuario = models.OneToOneField(
        Usuario, verbose_name="usuario del sistema", null=True, blank=True, on_delete=models.SET_NULL
    )
    activo = models.BooleanField("activo", default=True)

    class Meta:
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Producto(models.Model):
    nombre = models.CharField("nombre", max_length=120)
    ubicacion = models.CharField("lugar en el depósito", max_length=40, blank=True)
    activo = models.BooleanField("activo", default=True)

    class Meta:
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Variante(models.Model):
    """Una presentación del producto (1 litro, 5 litros...), con código, precio y stock propios."""

    producto = models.ForeignKey(Producto, related_name="variantes", on_delete=models.CASCADE)
    nombre = models.CharField("presentación", max_length=60, blank=True)
    codigo = models.CharField("código", max_length=30, unique=True)
    precio = models.PositiveIntegerField("precio de venta")
    precio_min = models.PositiveIntegerField("precio mínimo")
    precio_max = models.PositiveIntegerField("precio máximo")
    costo = models.PositiveIntegerField("costo", null=True, blank=True)
    stock = models.IntegerField("stock", default=0)
    activo = models.BooleanField("activo", default=True)

    class Meta:
        ordering = ["producto__nombre", "nombre"]

    @property
    def descripcion(self):
        return f"{self.producto.nombre} {self.nombre}".strip()

    def __str__(self):
        return self.descripcion


class Venta(models.Model):
    CONTADO = "contado"
    CREDITO = "credito"
    FORMAS = [(CONTADO, "Contado"), (CREDITO, "Crédito")]

    numero = models.PositiveIntegerField(unique=True)
    fecha = models.DateTimeField(default=timezone.now)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="ventas")
    forma_pago = models.CharField(max_length=8, choices=FORMAS)
    vence = models.DateField(null=True, blank=True)
    vendedor = models.ForeignKey(Vendedor, null=True, blank=True, on_delete=models.PROTECT, related_name="ventas")
    comision_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    comision = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField()
    usuario = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name="ventas")
    anulada = models.BooleanField(default=False)
    anulada_el = models.DateTimeField(null=True, blank=True)
    anulada_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    anulada_motivo = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-numero"]

    @property
    def numero_str(self):
        return f"{self.numero:06d}"

    @property
    def subtotal(self):
        return sin_iva(self.total)

    @property
    def iva(self):
        return self.total - self.subtotal

    def __str__(self):
        return f"Pedido Nº {self.numero_str}"


class VentaItem(models.Model):
    venta = models.ForeignKey(Venta, related_name="items", on_delete=models.CASCADE)
    variante = models.ForeignKey(Variante, on_delete=models.PROTECT)
    codigo = models.CharField(max_length=30)
    descripcion = models.CharField(max_length=200)
    cantidad = models.PositiveIntegerField()
    precio = models.PositiveIntegerField()
    # Costo (con IVA) en el momento de la venta; vacío si todavía no se cargó.
    costo = models.PositiveIntegerField(null=True, blank=True)

    @property
    def importe(self):
        return self.cantidad * self.precio

    @property
    def ganancia(self):
        """Precio sin IVA menos costo sin IVA, por la cantidad. None si falta el costo."""
        if self.costo is None:
            return None
        return sin_iva(self.importe) - sin_iva(self.cantidad * self.costo)


class Movimiento(models.Model):
    ENTRADA = "entrada"
    VENTA = "venta"
    MATERIAL = "material"
    AJUSTE = "ajuste"
    ANULACION = "anulacion"
    TIPOS = [
        (ENTRADA, "Entrada"),
        (VENTA, "Venta"),
        (MATERIAL, "Material a cliente"),
        (AJUSTE, "Ajuste"),
        (ANULACION, "Venta anulada"),
    ]

    variante = models.ForeignKey(Variante, related_name="movimientos", on_delete=models.PROTECT)
    tipo = models.CharField(max_length=10, choices=TIPOS)
    cantidad = models.IntegerField()  # positivo entra, negativo sale
    stock_despues = models.IntegerField()
    costo = models.PositiveIntegerField(null=True, blank=True)  # unitario con IVA
    proveedor = models.ForeignKey(Proveedor, null=True, blank=True, on_delete=models.PROTECT, related_name="entradas")
    cliente = models.ForeignKey(Cliente, null=True, blank=True, on_delete=models.PROTECT, related_name="materiales")
    venta = models.ForeignKey(Venta, null=True, blank=True, on_delete=models.PROTECT, related_name="movimientos")
    motivo = models.CharField(max_length=200, blank=True)
    usuario = models.ForeignKey(Usuario, on_delete=models.PROTECT)
    fecha = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-fecha", "-id"]

    @property
    def detalle(self):
        if self.venta_id:
            return str(self.venta)
        if self.proveedor_id:
            return self.proveedor.nombre
        if self.cliente_id:
            return self.cliente.nombre
        return self.motivo


class CuentaCobrar(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="cuentas")
    venta = models.OneToOneField(Venta, null=True, blank=True, on_delete=models.PROTECT, related_name="cuenta")
    concepto = models.CharField(max_length=120)
    importe = models.PositiveIntegerField()
    vence = models.DateField()
    cobrada_el = models.DateField(null=True, blank=True)
    cobrada_por = models.ForeignKey(Usuario, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    creada = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["vence", "id"]

    @property
    def vencida(self):
        return self.cobrada_el is None and self.vence < timezone.localdate()
