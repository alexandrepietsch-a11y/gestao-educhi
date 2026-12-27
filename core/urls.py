from django.contrib.auth import views as auth
from django.urls import path

from . import views

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("entrar/", auth.LoginView.as_view(template_name="core/entrar.html"), name="entrar"),
    path("salir/", auth.LogoutView.as_view(), name="salir"),
    # Ventas
    path("ventas/", views.ventas, name="ventas"),
    path("ventas/nueva/", views.venta_nueva, name="venta_nueva"),
    path("ventas/<int:pk>/", views.pedido, name="pedido"),
    path("ventas/<int:pk>/anular/", views.venta_anular, name="venta_anular"),
    # Stock
    path("entrada/", views.entrada, name="entrada"),
    path("entradas/sin-costo/", views.entradas_sin_costo, name="entradas_sin_costo"),
    path("material/", views.material, name="material"),
    path("productos/", views.productos, name="productos"),
    path("productos/nuevo/", views.producto_nuevo, name="producto_nuevo"),
    path("productos/<int:pk>/", views.producto, name="producto"),
    path("productos/<int:pk>/editar/", views.producto_editar, name="producto_editar"),
    path("productos/<int:pk>/presentacion/", views.variante_nueva, name="variante_nueva"),
    path("presentaciones/<int:pk>/", views.variante, name="variante"),
    path("presentaciones/<int:pk>/editar/", views.variante_editar, name="variante_editar"),
    path("presentaciones/<int:pk>/ajustar/", views.variante_ajustar, name="variante_ajustar"),
    # Registros
    path("clientes/", views.clientes, name="clientes"),
    path("clientes/nuevo/", views.cliente_form, name="cliente_nuevo"),
    path("clientes/<int:pk>/", views.cliente, name="cliente"),
    path("clientes/<int:pk>/editar/", views.cliente_form, name="cliente_editar"),
    path("proveedores/", views.proveedores, name="proveedores"),
    path("proveedores/nuevo/", views.proveedor_form, name="proveedor_nuevo"),
    path("proveedores/<int:pk>/", views.proveedor, name="proveedor"),
    path("proveedores/<int:pk>/editar/", views.proveedor_form, name="proveedor_editar"),
    path("vendedores/", views.vendedores, name="vendedores"),
    path("vendedores/nuevo/", views.vendedor_form, name="vendedor_nuevo"),
    path("vendedores/<int:pk>/editar/", views.vendedor_form, name="vendedor_editar"),
    path("usuarios/", views.usuarios, name="usuarios"),
    path("usuarios/nuevo/", views.usuario_form, name="usuario_nuevo"),
    path("usuarios/<int:pk>/editar/", views.usuario_form, name="usuario_editar"),
    # Dinero
    path("cobrar/", views.cobrar, name="cobrar"),
    path("cobrar/<int:pk>/", views.cobrar_cuenta, name="cobrar_cuenta"),
    path("cobrar/<int:pk>/deshacer/", views.cobrar_deshacer, name="cobrar_deshacer"),
]
