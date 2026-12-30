from decimal import Decimal

from django import forms
from django.contrib.auth.password_validation import validate_password

from .models import Cliente, Contrato, CuentaPagar, Producto, Proveedor, Usuario, Variante, Vehiculo, Vendedor


class GsField(forms.IntegerField):
    """Monto en guaraníes: acepta 82500 y también 82.500."""

    widget = forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off", "data-gs": "1"})

    def __init__(self, **kwargs):
        kwargs.setdefault("min_value", 0)
        super().__init__(**kwargs)

    def to_python(self, value):
        if isinstance(value, str):
            value = value.replace(".", "").replace(" ", "")
        return super().to_python(value)

    def prepare_value(self, value):
        if isinstance(value, int):
            return f"{value:,}".replace(",", ".")
        return value


class ClienteForm(forms.ModelForm):
    class Meta:
        model = Cliente
        fields = ["nombre", "telefono", "direccion", "activo"]


class ProveedorForm(forms.ModelForm):
    class Meta:
        model = Proveedor
        fields = ["nombre", "telefono", "direccion", "activo"]


class VendedorForm(forms.ModelForm):
    class Meta:
        model = Vendedor
        fields = ["nombre", "comision_pct", "usuario", "activo"]
        help_texts = {
            "comision_pct": "Porcentaje sobre el total de la venta con IVA. Ejemplo: 5",
            "usuario": "Opcional. Si lo elige, este vendedor aparece ya marcado cuando esa persona hace una venta.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["usuario"].empty_label = "Ninguno"


class ProductoForm(forms.ModelForm):
    class Meta:
        model = Producto
        fields = ["nombre", "ubicacion", "activo"]
        help_texts = {"ubicacion": "Ejemplo: A-1"}


class VarianteForm(forms.ModelForm):
    precio = GsField(label="Precio de venta (con IVA)")
    precio_min = GsField(label="Precio mínimo (con IVA)", help_text="El sistema no deja vender por menos.")
    precio_max = GsField(label="Precio máximo (con IVA)", help_text="Por encima de este precio el sistema solo avisa.")
    costo = GsField(
        label="Costo (con IVA)", required=False,
        help_text="Se actualiza solo con cada entrada de mercadería. Puede dejarlo vacío.",
    )

    class Meta:
        model = Variante
        fields = ["nombre", "codigo", "precio", "precio_min", "precio_max", "costo", "activo"]
        help_texts = {"nombre": "Ejemplo: 1 litro, 5 litros, Paquete x10. Puede quedar vacío."}

    def clean_codigo(self):
        return self.cleaned_data["codigo"].strip().upper()

    def clean(self):
        datos = super().clean()
        precio, minimo, maximo = datos.get("precio"), datos.get("precio_min"), datos.get("precio_max")
        if None not in (precio, minimo, maximo):
            if minimo > precio:
                self.add_error("precio_min", "El mínimo no puede ser mayor que el precio de venta.")
            if maximo < precio:
                self.add_error("precio_max", "El máximo no puede ser menor que el precio de venta.")
        return datos


class VarianteNuevaForm(VarianteForm):
    stock_inicial = forms.IntegerField(
        label="Stock que hay ahora", min_value=0, initial=0,
        help_text="La cantidad que hay hoy en el depósito.",
    )

    class Meta(VarianteForm.Meta):
        fields = ["nombre", "codigo", "precio", "precio_min", "precio_max", "costo"]


class UsuarioForm(forms.ModelForm):
    clave = forms.CharField(label="Contraseña", required=False, widget=forms.PasswordInput(render_value=False))

    class Meta:
        model = Usuario
        fields = ["first_name", "username", "perfil", "is_active"]
        labels = {"first_name": "Nombre", "username": "Usuario para entrar", "is_active": "Activo"}
        help_texts = {"username": "Una sola palabra, sin espacios. Ejemplo: rosa", "is_active": ""}

    def __init__(self, *args, es_uno_mismo=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        if self.instance.pk:
            self.fields["clave"].help_text = "Déjela vacía para no cambiarla."
        else:
            self.fields["clave"].required = True
            self.fields["clave"].help_text = "Mínimo 6 letras o números."
        if es_uno_mismo:
            # Nadie se quita a sí mismo el acceso de administrador.
            del self.fields["perfil"]
            del self.fields["is_active"]

    def clean_clave(self):
        clave = self.cleaned_data.get("clave")
        if clave:
            validate_password(clave)
        return clave

    def save(self, commit=True):
        usuario = super().save(commit=False)
        if self.cleaned_data.get("clave"):
            usuario.set_password(self.cleaned_data["clave"])
        if commit:
            usuario.save()
        return usuario


class Fecha(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class ContratoForm(forms.ModelForm):
    valor = GsField(label="Valor mensual (sin IVA)", help_text="El sistema le suma el 10% de IVA al cobrar.")

    class Meta:
        model = Contrato
        fields = ["cliente", "descripcion", "valor", "dia_vencimiento", "inicio"]
        widgets = {"inicio": Fecha()}
        labels = {"inicio": "Cobrar desde el mes de"}
        help_texts = {
            "descripcion": "Ejemplo: Limpieza diaria de oficinas",
            "dia_vencimiento": "Día del mes en que vence el pago. El servicio de un mes vence ese día del mes siguiente.",
            "inicio": "Elija cualquier día del primer mes que se cobra.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cliente"].queryset = Cliente.objects.filter(activo=True)
        self.fields["cliente"].empty_label = "— Elija el cliente —"
        if self.instance.pk:
            # Una vez creado, el mes de inicio ya generó cobros: no se cambia.
            del self.fields["inicio"]

    def clean_dia_vencimiento(self):
        dia = self.cleaned_data["dia_vencimiento"]
        if not 1 <= dia <= 31:
            raise forms.ValidationError("Escriba un día entre 1 y 31.")
        return dia


class VehiculoForm(forms.ModelForm):
    class Meta:
        model = Vehiculo
        fields = ["nombre", "chapa", "activo"]


class LitrosField(forms.DecimalField):
    """Litros con hasta dos decimales: acepta 45,5 y 45.5."""

    widget = forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off"})

    def __init__(self, **kwargs):
        kwargs.setdefault("max_digits", 8)
        kwargs.setdefault("decimal_places", 2)
        kwargs.setdefault("min_value", Decimal("0.01"))
        super().__init__(**kwargs)

    def to_python(self, value):
        if isinstance(value, str):
            value = value.replace(",", ".").strip()
        return super().to_python(value)


def validar_km(vehiculo, km, excluir=None):
    """El kilometraje de una carga de combustible no puede ser menor que el último registrado."""
    from .services import km_anterior
    anterior = km_anterior(vehiculo, excluir=excluir)
    if anterior is not None and km <= anterior:
        raise forms.ValidationError(
            f"El kilometraje tiene que ser mayor que el anterior ({anterior:,} km).".replace(",", ".")
        )


class CombustibleForm(forms.ModelForm):
    """Carga de combustible de un vehículo: lo mínimo para calcular el consumo."""

    km = GsField(label="Kilometraje ahora", min_value=1, help_text="El número que marca el tablero del vehículo.")
    litros = LitrosField(label="Litros cargados")
    importe = GsField(label="Cuánto se pagó (Gs.)", min_value=1)

    class Meta:
        model = CuentaPagar
        fields = ["fecha", "km", "litros", "importe", "proveedor"]
        widgets = {"fecha": Fecha()}
        labels = {"fecha": "Fecha de la carga", "proveedor": "Estación de servicio (opcional)"}

    def __init__(self, *args, vehiculo, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehiculo = vehiculo
        self.fields["proveedor"].queryset = Proveedor.objects.filter(activo=True)
        self.fields["proveedor"].empty_label = "Sin indicar"

    def clean_km(self):
        km = self.cleaned_data["km"]
        validar_km(self.vehiculo, km, excluir=self.instance.pk)
        return km


class CuentaPagarForm(forms.ModelForm):
    importe = GsField(label="Importe (con IVA)", min_value=1)
    km = GsField(label="Kilometraje del vehículo", required=False, min_value=1,
                 help_text="Obligatorio en combustible. En mantenimiento y cambio de aceite, conviene ponerlo.")
    litros = LitrosField(label="Litros cargados", required=False, help_text="Solo para combustible.")

    class Meta:
        model = CuentaPagar
        fields = ["categoria", "descripcion", "importe", "fecha", "vence", "proveedor", "vehiculo", "km", "litros"]
        widgets = {"fecha": Fecha(), "vence": Fecha()}
        help_texts = {
            "vehiculo": "Obligatorio para combustible, mantenimiento y cambio de aceite.",
            "vence": "Si ya está pagada, ponga la fecha del gasto y márquela como pagada después.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["proveedor"].queryset = Proveedor.objects.filter(activo=True)
        self.fields["proveedor"].empty_label = "Sin proveedor"
        self.fields["vehiculo"].queryset = Vehiculo.objects.filter(activo=True)
        self.fields["vehiculo"].empty_label = "Ninguno"

    def clean(self):
        datos = super().clean()
        if datos.get("categoria") in CuentaPagar.DE_VEHICULO and not datos.get("vehiculo"):
            self.add_error("vehiculo", "Elija el vehículo de este gasto.")
        if datos.get("categoria") == CuentaPagar.COMBUSTIBLE:
            for campo, mensaje in (("km", "Escriba el kilometraje del vehículo."), ("litros", "Escriba los litros cargados.")):
                if not datos.get(campo) and campo not in self.errors:
                    self.add_error(campo, mensaje)
            if datos.get("km") and datos.get("vehiculo"):
                try:
                    validar_km(datos["vehiculo"], datos["km"], excluir=self.instance.pk)
                except forms.ValidationError as error:
                    self.add_error("km", error)
        else:
            datos["litros"] = None
        return datos


class PlanillaForm(forms.Form):
    archivo = forms.FileField(label="Planilla (Excel .xlsx o .csv)")
