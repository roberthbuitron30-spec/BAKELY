from django.urls import include, path
from rest_framework.authtoken.views import obtain_auth_token
from rest_framework.routers import DefaultRouter

from . import api_views as v

r = DefaultRouter()
r.register("catalogo", v.CatalogoPublicoViewSet, basename="catalogo")
# 1 · Abastecimiento
r.register("abastecimiento/proveedores", v.ProveedorViewSet, basename="proveedor")
r.register("abastecimiento/ordenes-compra", v.OrdenCompraViewSet, basename="orden-compra")
# 2 · Producción
r.register("produccion/ordenes", v.OrdenProduccionViewSet, basename="orden-produccion")
r.register("produccion/equipos", v.EquipoViewSet, basename="equipo")
r.register("produccion/ebr", v.RegistroEtapaViewSet, basename="ebr")
r.register("produccion/lotes", v.LoteViewSet, basename="lote")
# 3 · Inventarios
r.register("inventarios/productos", v.ProductoViewSet, basename="producto")
r.register("inventarios/ubicaciones", v.UbicacionViewSet, basename="ubicacion")
r.register("inventarios/existencias", v.ExistenciaViewSet, basename="existencia")
r.register("inventarios/kardex", v.KardexViewSet, basename="kardex")
r.register("inventarios/conteos", v.ConteoViewSet, basename="conteo")
# 4 · Distribución
r.register("distribucion/vehiculos", v.VehiculoViewSet, basename="vehiculo")
r.register("distribucion/destinos", v.DestinoViewSet, basename="destino")
r.register("distribucion/despachos", v.DespachoViewSet, basename="despacho")
r.register("distribucion/rutas", v.RutaViewSet, basename="ruta")
# 5 · Ventas
r.register("ventas/clientes", v.ClienteViewSet, basename="cliente")
r.register("ventas/pedidos", v.PedidoViewSet, basename="pedido")
r.register("ventas/facturas", v.VentaViewSet, basename="venta")
r.register("ventas/reclamos", v.ReclamoViewSet, basename="reclamo")
# 6 · Talento · 7 · Contabilidad
r.register("talento/auditoria", v.AuditoriaViewSet, basename="auditoria")
r.register("contabilidad/cuentas", v.CuentaViewSet, basename="cuenta")
r.register("contabilidad/asientos", v.AsientoViewSet, basename="asiento")

urlpatterns = [
    path("token/", obtain_auth_token, name="api_token"),
    path("trazabilidad/buscar/", v.trazabilidad_publica_buscar, name="api_trazabilidad_buscar"),
    path("trazabilidad/interna/", v.trazabilidad_interna, name="api_trazabilidad_interna"),
    path("trazabilidad/<uuid:token>/", v.trazabilidad_publica, name="api_trazabilidad"),
    path("codigos/", v.resolver_codigo, name="api_codigos"),
    path("abastecimiento/necesidades/", v.necesidades_compra, name="api_necesidades"),
    path("produccion/lecturas/", v.lectura_manual, name="api_lectura_manual"),
    path("inventarios/alertas/", v.alertas_stock, name="api_alertas"),
    path("talento/usuarios/", v.usuarios_api, name="api_usuarios"),
    path("contabilidad/reportes/", v.reportes_contables, name="api_reportes_contables"),
    path("analitica/", v.analitica_api, name="api_analitica"),
    path("analitica/<str:modulo>/", v.analitica_api, name="api_analitica_modulo"),
    path("asistente/<str:modulo>/", v.asistente, name="api_asistente"),
    path("iot/lecturas/", v.iot_lecturas, name="api_iot_lecturas"),
    # Compatibilidad con la ruta del contrato CEDI de v1
    path("cedi/despachos/<int:pk>/contrato/", v.DespachoViewSet.as_view({"get": "contrato"}), name="api_contrato_v1"),
    path("cedi/confirmacion/", v.cedi_confirmacion, name="api_cedi_confirmacion"),
    path("", include(r.urls)),
]
