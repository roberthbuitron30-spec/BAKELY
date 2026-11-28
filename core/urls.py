from django.contrib.auth.views import LogoutView
from django.urls import path

from . import exports, views

app_name = "core"

urlpatterns = [
    # Público
    path("", views.landing, name="landing"),
    path("contadores.json", views.contadores_json, name="contadores_json"),
    path("tienda/", views.catalogo, name="catalogo"),
    path("tienda/producto/<str:codigo>/", views.producto_detalle, name="producto_detalle"),
    path("tienda/carrito/", views.carrito, name="carrito"),
    path("tienda/carrito/agregar/<str:codigo>/", views.carrito_agregar, name="carrito_agregar"),
    path("tienda/carrito/quitar/<str:codigo>/", views.carrito_quitar, name="carrito_quitar"),
    path("trazabilidad/", views.trazabilidad_buscar, name="trazabilidad"),
    path("trazabilidad/<uuid:token>/", views.trazabilidad_detalle, name="trazabilidad_detalle"),

    # Asistentes (texto y voz)
    path("asistente/<str:modulo>/", views.asistente_api, name="asistente_api"),
    path("asistente/<str:modulo>/historial/", views.asistente_historial, name="asistente_historial"),
    path("asistente/<str:modulo>/reiniciar/", views.asistente_reiniciar, name="asistente_reiniciar"),

    # Terminal
    path("planta/login/", views.TerminalLoginView.as_view(), name="login"),
    path("planta/logout/", LogoutView.as_view(), name="logout"),
    path("planta/", views.planta_dashboard, name="planta_dashboard"),
    path("planta/estado.json", views.planta_estado_json, name="planta_estado_json"),

    # 1 · Abastecimiento
    path("planta/abastecimiento/", views.abastecimiento, name="abastecimiento"),
    path("planta/abastecimiento/oc/<int:pk>/", views.oc_detalle, name="oc_detalle"),
    path("planta/abastecimiento/oc/<int:pk>/accion/", views.oc_accion, name="oc_accion"),
    path("planta/abastecimiento/proveedor/<int:pk>/", views.proveedor_detalle, name="proveedor_detalle"),

    # 2 · Producción
    path("planta/ordenes/", views.ordenes, name="ordenes"),
    path("planta/ordenes/<int:pk>/", views.orden_detalle, name="orden_detalle"),
    path("planta/ordenes/<int:pk>/registrar/", views.registrar_etapa, name="registrar_etapa"),
    path("planta/ordenes/<int:pk>/movimiento/", views.orden_movimiento, name="orden_movimiento"),
    path("planta/registros/<int:pk>/aprobar/", views.aprobar_registro, name="aprobar_registro"),
    path("planta/lotes/<str:codigo>/", views.lote_detalle, name="lote_detalle"),
    path("planta/lotes/<str:codigo>/liberacion/", views.lote_liberar, name="lote_liberar"),
    path("planta/lotes/<str:codigo>/cajas/", views.lote_cajas, name="lote_cajas"),
    path("planta/lotes/<str:codigo>/etiquetas/<str:tipo>.pdf", views.lote_etiquetas, name="lote_etiquetas"),

    # 3 · Inventarios
    path("planta/inventarios/", views.inventarios, name="inventarios"),
    path("planta/inventarios/conteo/", views.conteo_registrar, name="conteo_registrar"),
    path("planta/inventarios/conteo/<int:pk>/ajustar/", views.conteo_ajustar, name="conteo_ajustar"),
    path("planta/wms/", views.wms, name="wms"),
    path("planta/wms/movimiento/", views.wms_movimiento, name="wms_movimiento"),
    path("planta/wms/picking/<str:codigo>/", views.picking_sugerido, name="picking_sugerido"),

    # 4 · Distribución
    path("planta/distribucion/", views.distribucion, name="distribucion"),
    path("planta/despachos/", views.distribucion, name="despachos"),
    path("planta/despachos/<int:pk>/", views.despacho_detalle, name="despacho_detalle"),
    path("planta/despachos/<int:pk>/accion/", views.despacho_accion, name="despacho_accion"),
    path("planta/rutas/nueva/", views.ruta_crear, name="ruta_crear"),
    path("planta/rutas/<int:pk>/", views.ruta_detalle, name="ruta_detalle"),

    # 5 · Clientes y ventas
    path("planta/ventas/", views.ventas, name="ventas"),
    path("planta/ventas/pedido/<int:pk>/", views.pedido_detalle, name="pedido_detalle"),
    path("planta/ventas/pedido/<int:pk>/accion/", views.pedido_accion, name="pedido_accion"),
    path("planta/ventas/cliente/<int:pk>/", views.cliente_detalle, name="cliente_detalle"),
    path("planta/ventas/reclamo/nuevo/", views.reclamo_nuevo, name="reclamo_nuevo"),
    path("planta/ventas/reclamo/<int:pk>/", views.reclamo_detalle, name="reclamo_detalle"),

    # 6 · Talento humano
    path("planta/usuarios/", views.usuarios, name="usuarios"),
    path("planta/usuarios/nuevo/", views.usuario_editar, name="usuario_nuevo"),
    path("planta/usuarios/<int:pk>/", views.usuario_editar, name="usuario_editar"),
    path("planta/usuarios/<int:pk>/estacion/", views.usuario_toggle_estacion, name="usuario_toggle_estacion"),

    # 7 · Contabilidad
    path("planta/contabilidad/", views.contabilidad, name="contabilidad"),
    path("planta/contabilidad/mayor/<str:codigo>/", views.libro_mayor, name="libro_mayor"),

    # Trazabilidad y analítica
    path("planta/trazabilidad/", views.trazabilidad_interna, name="trazabilidad_interna"),
    path("planta/analitica/", views.analitica_panel, name="analitica"),

    # Informes
    path("planta/reportes/", exports.reportes, name="reportes"),
    path("planta/reportes/ebr/<str:codigo>.pdf", exports.exportar_ebr_pdf, name="exportar_ebr"),
    path("planta/reportes/auditoria.<str:ext>", exports.exportar_auditoria, name="exportar_auditoria"),
    path("planta/reportes/kardex.<str:ext>", exports.exportar_kardex, name="exportar_kardex"),
    path("planta/reportes/manifiesto/<int:pk>.<str:ext>", exports.exportar_manifiesto, name="exportar_manifiesto"),
    path("planta/reportes/analitica.xlsx", exports.exportar_analitica, name="exportar_analitica"),
    path("planta/reportes/libro-diario.xlsx", exports.exportar_libro_diario, name="exportar_libro_diario"),
]
