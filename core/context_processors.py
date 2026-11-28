from django.conf import settings

from .models import Modulo
from .permissions import es_admin, es_personal_planta, estacion_de, mapa_modulos, mapa_permisos, rol_de

# (código, nombre corto, icono Lucide, url name) — orden del flujo ERP
NAV_MODULOS = [
    ("ABAST", "Abastecimiento", "truck", "core:abastecimiento"),
    ("PROD", "Producción", "factory", "core:ordenes"),
    ("INV", "Inventarios", "warehouse", "core:inventarios"),
    ("DIST", "Distribución", "route", "core:distribucion"),
    ("VENTAS", "Clientes y ventas", "shopping-cart", "core:ventas"),
    ("RRHH", "Talento humano", "users", "core:usuarios"),
    ("CONTA", "Contabilidad", "landmark", "core:contabilidad"),
    ("TRAZA", "Trazabilidad", "qr-code", "core:trazabilidad_interna"),
]


# Módulo del asistente según la pantalla (prefijo del nombre de URL)
URL_MODULO = [
    (("abastecimiento", "oc_", "proveedor"), "ABAST"),
    (("orden", "lote", "registrar_etapa", "aprobar_registro"), "PROD"),
    (("inventarios", "wms", "conteo", "picking"), "INV"),
    (("distribucion", "despacho", "ruta"), "DIST"),
    (("ventas", "pedido", "cliente_detalle", "reclamo"), "VENTAS"),
    (("usuario",), "RRHH"),
    (("contabilidad", "libro_mayor"), "CONTA"),
]
MODULO_POR_ROL = {"COMPRAS": "ABAST", "COMERCIAL": "VENTAS", "LOGISTICA": "DIST", "CONTADOR": "CONTA"}
PUBLICAS = {"landing", "catalogo", "producto_detalle", "carrito", "trazabilidad", "trazabilidad_detalle"}


def asistente_para(request, modulos):
    from .chat.bots import BOTS
    nombre = getattr(getattr(request, "resolver_match", None), "url_name", "") or ""
    if nombre in PUBLICAS:
        modulo = "CLIENTE"
    elif nombre.startswith(("login",)):
        return None
    else:
        modulo = next((m for prefijos, m in URL_MODULO if nombre.startswith(prefijos)), None)
        if modulo is None:
            modulo = MODULO_POR_ROL.get(rol_de(request.user) or "", "PROD")
        if modulos.get(modulo, 0) < 1:
            modulo = next((m for m in ("PROD", "INV", "VENTAS", "DIST", "ABAST", "CONTA", "RRHH") if modulos.get(m, 0) >= 1), None)
        if modulo is None:
            return None
    bot = BOTS[modulo]
    return {"modulo": modulo, "titulo": bot.titulo, "ejemplos": bot.ejemplos}


def bakely(request):
    user = request.user
    ctx = {"BAKELY": settings.BAKELY}
    if user.is_authenticated:
        modulos = mapa_modulos(user)
        ctx.update({
            "rol_usuario": rol_de(user), "es_admin": es_admin(user), "es_personal_planta": es_personal_planta(user),
            "mi_estacion": estacion_de(user), "permisos_estacion": mapa_permisos(user), "niveles_modulo": modulos,
            "nav_modulos": [{"codigo": c, "nombre": n, "icono": i, "url": u} for c, n, i, u in NAV_MODULOS
                            if modulos.get(c, 0) >= 1],
        })
    ctx["asistente"] = asistente_para(request, ctx.get("niveles_modulo", {})) or {
        "modulo": "CLIENTE",
        "titulo": "Asistente BAKELY",
        "ejemplos": ["¿Qué productos tienen?", "¿Cómo rastreo mi lote?"],
    }
    carrito = request.session.get("carrito", {}) if hasattr(request, "session") else {}
    ctx["carrito_items"] = sum(carrito.values()) if carrito else 0
    return ctx
