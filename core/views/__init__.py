"""Vistas HTML por módulo. La regla de permisos vive en core.permissions y se vuelve a aplicar en los servicios."""
from .abastecimiento import abastecimiento, oc_accion, oc_detalle, proveedor_detalle  # noqa: F401
from .administracion import (  # noqa: F401
    analitica_panel, contabilidad, libro_mayor, trazabilidad_interna, usuario_editar, usuario_toggle_estacion, usuarios,
)
from .asistente import asistente_api, asistente_historial, asistente_reiniciar  # noqa: F401
from .distribucion import despacho_accion, despacho_detalle, distribucion, ruta_crear, ruta_detalle  # noqa: F401
from .inventario import conteo_ajustar, conteo_registrar, inventarios, picking_sugerido, wms, wms_movimiento  # noqa: F401
from .produccion import (  # noqa: F401
    aprobar_registro, lote_cajas, lote_detalle, lote_etiquetas, lote_liberar, orden_detalle, orden_movimiento, ordenes,
    planta_dashboard, planta_estado_json, registrar_etapa,
)
from .publico import (  # noqa: F401
    TerminalLoginView, carrito, carrito_agregar, carrito_quitar, catalogo, contadores_json, landing, producto_detalle,
    trazabilidad_buscar, trazabilidad_detalle,
)
from .ventas import (  # noqa: F401
    cliente_detalle, pedido_accion, pedido_detalle, reclamo_detalle, reclamo_nuevo, ventas,
)
