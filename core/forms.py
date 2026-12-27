from django import forms
from django.contrib.auth.password_validation import validate_password

from .models import Cliente, Producto, Proveedor, Usuario, Variante, Vendedor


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
