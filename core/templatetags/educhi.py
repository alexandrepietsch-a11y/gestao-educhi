from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.filter
def miles(valor):
    """82500 -> 82.500"""
    if valor is None or valor == "":
        return ""
    return f"{int(valor):,}".replace(",", ".")


@register.filter
def gs(valor):
    if valor is None or valor == "":
        return ""
    return "Gs. " + miles(valor)


@register.filter
def pct(valor):
    """5.00 -> 5 ; 2.50 -> 2,5"""
    texto = f"{valor:f}".rstrip("0").rstrip(".") if valor is not None else "0"
    return texto.replace(".", ",")


@register.simple_tag
def logo_url():
    """URL del logo si existe core/static/core/logo.png; vacío si todavía no se cargó."""
    return static("core/logo.png") if finders.find("core/logo.png") else ""
