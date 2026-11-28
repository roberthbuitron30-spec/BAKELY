"""
BAKELY · Capa de servicios (reglas de negocio por módulo).

Las vistas HTML, la API, los asistentes y los comandos llaman a estas funciones; ninguna escribe
inventario, contabilidad o trazabilidad por su cuenta. Se re-exportan aquí los nombres que usaba
v1 (`from core import services; services.registrar_movimiento(...)`).
"""
from .auditoria import auditar, crear_con_codigo, diff_campos, guardar_con_auditoria, siguiente_codigo, snapshot
from .distribucion import CONTRATO_VERSION, confirmar_despacho, construir_contrato_cedi, enviar_json
from .inventario import registrar_movimiento, sugerir_picking
from .iot import procesar_lectura_iot
from .produccion import liberar_lote, retener_lote

__all__ = [
    "auditar", "crear_con_codigo", "diff_campos", "guardar_con_auditoria", "siguiente_codigo", "snapshot",
    "CONTRATO_VERSION", "confirmar_despacho", "construir_contrato_cedi", "enviar_json",
    "registrar_movimiento", "sugerir_picking", "procesar_lectura_iot", "liberar_lote", "retener_lote",
]
