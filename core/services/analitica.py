"""
Analítica de datos · indicadores calculados SOLO con datos registrados.

Cada indicador es un dict:
  {clave, nombre, valor, unidad, disponible, motivo, base}
Si faltan datos, `disponible` es False y `motivo` explica qué falta; nunca se rellena con supuestos.
`base` indica sobre cuántos registros se calculó (para leer la cifra con criterio).
"""
import math
import statistics
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Avg, Count, F, Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from ..models import (
    ConteoCiclico, CorteDestilacion, DetalleOrdenCompra, DetallePedido, Despacho, Equipo, Existencia, LecturaIoT, Lote,
    MovimientoKardex, OrdenCompra, OrdenProduccion, Pedido, Producto, Proveedor, RecepcionCompra, Reclamo,
    RegistroAuditoria, RegistroEtapa, Rol, Ruta, Venta,
)

CERO = Decimal("0")
Z_95 = Decimal("1.65")


def ind(clave, nombre, valor=None, unidad="", motivo=None, base=None):
    return {"clave": clave, "nombre": nombre, "valor": valor, "unidad": unidad, "disponible": valor is not None,
            "motivo": None if valor is not None else (motivo or "Sin datos registrados en el periodo."), "base": base}


def periodo(desde=None, hasta=None, dias=90):
    hasta = hasta or timezone.now()
    desde = desde or (hasta - timedelta(days=dias))
    return desde, hasta


def _pct(a, b, dec=1):
    return round(Decimal(a) / Decimal(b) * 100, dec) if b else None


# =============================================================================
# 1. Abastecimiento
# =============================================================================
def abastecimiento(desde=None, hasta=None):
    desde, hasta = periodo(desde, hasta)
    recs = list(RecepcionCompra.objects.filter(fecha__range=(desde, hasta)).select_related("linea__orden__proveedor",
                                                                                            "linea__producto"))
    a_tiempo = sum(1 for r in recs if r.a_tiempo)
    dias = [r.dias_abastecimiento for r in recs]
    recibido = sum((r.cantidad_recibida for r in recs), CERO)
    rechazado = sum((r.cantidad_rechazada for r in recs), CERO)
    monto = sum((r.cantidad_aceptada * r.linea.costo_unitario for r in recs), CERO)
    ocs = OrdenCompra.objects.filter(fecha_emision__range=(desde.date(), hasta.date())).exclude(estado="ANULADA")
    completas = [oc for oc in ocs if oc.estado in ("RECIBIDA", "CERRADA")]
    otif = [oc for oc in completas
            if all(r.a_tiempo for d in oc.detalles.all() for r in d.recepciones.all())]
    indicadores = [
        ind("cumplimiento_entrega", "Recepciones a tiempo", _pct(a_tiempo, len(recs)), "%",
            "No hay recepciones en el periodo.", len(recs)),
        ind("otif", "OC completas y a tiempo", _pct(len(otif), len(completas)), "%",
            "Ninguna OC del periodo se ha recibido completa.", len(completas)),
        ind("tiempo_abastecimiento", "Tiempo de abastecimiento promedio",
            round(Decimal(statistics.mean(dias)), 1) if dias else None, "días", None, len(recs)),
        ind("costo_adquisicion", "Costo de adquisición del periodo", round(monto, 2) if recs else None, "USD",
            None, len(recs)),
        ind("tasa_rechazo", "Cantidad rechazada en inspección", _pct(rechazado, recibido), "%", None, len(recs)),
    ]
    por_prov = []
    for p in Proveedor.objects.filter(activo=True):
        rp = [r for r in recs if r.linea.orden.proveedor_id == p.pk]
        por_prov.append({
            "proveedor": p, "recepciones": len(rp),
            "a_tiempo_pct": _pct(sum(1 for r in rp if r.a_tiempo), len(rp)),
            "lead_time": round(statistics.mean([r.dias_abastecimiento for r in rp]), 1) if rp else None,
            "rechazo_pct": _pct(sum((r.cantidad_rechazada for r in rp), CERO), sum((r.cantidad_recibida for r in rp), CERO)),
            "monto": round(sum((r.cantidad_aceptada * r.linea.costo_unitario for r in rp), CERO), 2),
            "ocs_abiertas": p.ordenes_compra.filter(estado__in=["BORRADOR", "APROBADA", "PARCIAL"]).count(),
        })
    costo_insumo = []
    for prod_id in {r.linea.producto_id for r in recs}:
        rp = [r for r in recs if r.linea.producto_id == prod_id]
        q = sum((r.cantidad_aceptada for r in rp), CERO)
        v = sum((r.cantidad_aceptada * r.linea.costo_unitario for r in rp), CERO)
        costo_insumo.append({"producto": rp[0].linea.producto, "cantidad": q,
                             "costo_unitario_promedio": round(v / q, 4) if q else None, "monto": round(v, 2)})
    return {"indicadores": indicadores, "por_proveedor": por_prov, "costo_por_insumo": costo_insumo,
            "desde": desde, "hasta": hasta}


# =============================================================================
# 2. Producción
# =============================================================================
def produccion(desde=None, hasta=None):
    desde, hasta = periodo(desde, hasta)
    ordenes = list(OrdenProduccion.objects.filter(fecha_planificada__range=(desde.date(), hasta.date()))
                   .exclude(estado="ANULADA").select_related("producto"))
    cumpl = [o.cumplimiento_pct for o in ordenes if o.estado == "CERRADA" and o.cumplimiento_pct is not None]
    balances = [(o, o.balance_materia()) for o in ordenes]
    rend_a = [b["rendimiento_pct"] for o, b in balances if o.linea == "ALMIDON" and b["rendimiento_pct"] is not None]
    merma_a = [b["merma_pct"] for o, b in balances if o.linea == "ALMIDON" and b["merma_pct"] is not None]
    recup_b = [b.get("recuperacion_corazon_pct") for o, b in balances if b.get("recuperacion_corazon_pct") is not None]
    regs = RegistroEtapa.objects.filter(fecha__range=(desde, hasta)).exclude(control="GEN")
    conformes = regs.filter(conforme=True).count()
    equipos_cap = Equipo.objects.filter(capacidad_diaria__isnull=False)
    lect = dict(LecturaIoT.objects.filter(timestamp__range=(desde, hasta)).values_list("origen").annotate(n=Count("id")))
    verificados = Equipo.objects.filter(sensor_verificado=True).count()
    utilizacion = None
    motivo_util = "Registre la capacidad diaria de los equipos para calcular la utilización."
    if equipos_cap.exists():
        dias = max((hasta - desde).days, 1)
        cap = defaultdict(lambda: CERO)
        for e in equipos_cap:
            cap[e.pk] = e.capacidad_diaria * dias
        prod_eq = defaultdict(lambda: CERO)
        for o in ordenes:
            if o.equipo_id in cap:
                prod_eq[o.equipo_id] += o.cantidad_ejecutada
        total_cap = sum(cap.values(), CERO)
        utilizacion = _pct(sum(prod_eq.values(), CERO), total_cap) if total_cap else None
    indicadores = [
        ind("cumplimiento_plan", "Cumplimiento del plan (órdenes cerradas)",
            round(Decimal(statistics.mean(cumpl)), 1) if cumpl else None, "%", "No hay órdenes cerradas en el periodo.",
            len(cumpl)),
        ind("rendimiento_almidon", "Rendimiento almidón / tubérculo",
            round(Decimal(statistics.mean(rend_a)), 2) if rend_a else None, "%",
            "Sin órdenes de almidón con consumos y producción en kg.", len(rend_a)),
        ind("merma_almidon", "Merma línea A (pulpa, fibra y agua)", round(Decimal(statistics.mean(merma_a)), 2) if merma_a else None,
            "%", None, len(merma_a)),
        ind("recuperacion_alcohol", "Recuperación de alcohol en corazón (PCC-1)",
            round(Decimal(statistics.mean(recup_b)), 2) if recup_b else None, "%", "Sin cortes de destilación.",
            len(recup_b)),
        ind("conformidad_pcc", "Controles PC/PCC conformes", _pct(conformes, regs.count()), "%",
            "Sin controles registrados.", regs.count()),
        ind("utilizacion_capacidad", "Utilización de capacidad", utilizacion, "%", motivo_util,
            equipos_cap.count() or None),
    ]
    return {
        "indicadores": indicadores,
        "ordenes": [{"orden": o, "planificado": o.cantidad_planificada, "ejecutado": o.cantidad_ejecutada,
                     "cumplimiento_pct": o.cumplimiento_pct, **{k: b.get(k) for k in
                     ("rendimiento_pct", "merma_pct", "recuperacion_corazon_pct", "motivo")}} for o, b in balances],
        "lecturas_por_origen": lect, "sensores_verificados": verificados,
        "nota_sensores": ("Ningún equipo tiene sensor verificado: las lecturas son manuales o simuladas."
                          if not verificados else f"{verificados} equipo(s) con sensor verificado."),
        "desde": desde, "hasta": hasta,
    }


# =============================================================================
# 3. Inventarios
# =============================================================================
def demanda_diaria(producto: Producto, dias=90):
    """Demanda (salidas + consumos) por día. None si el historial es insuficiente (< 30 días o < 3 movimientos)."""
    desde = timezone.now() - timedelta(days=dias)
    movs = MovimientoKardex.objects.filter(lote__producto=producto, tipo__in=["SALIDA", "CONSUMO"], fecha__gte=desde)
    if movs.count() < 3:
        return None, None, "Menos de 3 salidas/consumos en 90 días."
    primero = movs.order_by("fecha").first().fecha
    span = max((timezone.now() - primero).days, 1)
    if span < 30:
        return None, None, f"Historial de {span} días; se necesitan al menos 30."
    por_dia = defaultdict(lambda: CERO)
    for m in movs:
        por_dia[timezone.localtime(m.fecha).date()] += m.cantidad
    serie = [por_dia.get((timezone.localdate() - timedelta(days=i)), CERO) for i in range(span)]
    media = sum(serie, CERO) / span
    sigma = Decimal(str(statistics.pstdev([float(x) for x in serie])))
    return media, sigma, None


def lead_time(producto: Producto):
    if producto.lead_time_dias:
        return Decimal(producto.lead_time_dias), "registrado en el producto"
    recs = RecepcionCompra.objects.filter(linea__producto=producto)
    if recs.exists():
        return Decimal(str(round(statistics.mean([r.dias_abastecimiento for r in recs]), 1))), \
            f"promedio de {recs.count()} recepciones"
    if producto.categoria.tipo == "PT":
        ops = OrdenProduccion.objects.filter(producto=producto, estado="CERRADA", fecha_inicio__isnull=False,
                                             fecha_cierre__isnull=False)
        if ops.exists():
            dias = [max((o.fecha_cierre - o.fecha_inicio).total_seconds() / 86400, 0.5) for o in ops]
            return Decimal(str(round(statistics.mean(dias), 1))), f"ciclo de producción de {len(dias)} órdenes"
        return None, "sin órdenes cerradas para medir el ciclo de producción"
    acordado = producto.proveedores.filter(lead_time_acordado_dias__isnull=False).aggregate(a=Avg("lead_time_acordado_dias"))["a"]
    if acordado:
        return Decimal(str(acordado)), "acordado con proveedores"
    return None, "sin tiempo de abastecimiento registrado"


def punto_reorden(producto: Producto):
    """ROP = demanda diaria × lead time + stock de seguridad (z=1,65 · σ · √LT)."""
    if producto.punto_reorden is not None:
        return {"disponible": True, "valor": producto.punto_reorden, "metodo": "registrado manualmente"}
    media, sigma, motivo = demanda_diaria(producto)
    lt, fuente = lead_time(producto)
    if media is None or lt is None:
        return {"disponible": False, "valor": None, "motivo": motivo or f"No se calcula: {fuente}."}
    ss = producto.stock_seguridad if producto.stock_seguridad is not None else \
        (Z_95 * sigma * Decimal(str(math.sqrt(float(lt))))).quantize(Decimal("0.001"))
    return {"disponible": True, "valor": (media * lt + ss).quantize(Decimal("0.001")), "stock_seguridad": ss,
            "demanda_diaria": media.quantize(Decimal("0.001")), "lead_time": lt,
            "metodo": f"demanda 90 días · lead time {fuente}"}


def inventarios(desde=None, hasta=None):
    from .inventario import alertas_stock
    desde, hasta = periodo(desde, hasta)
    valor, sin_costo = CERO, 0
    for e in Existencia.objects.filter(cantidad__gt=0).select_related("lote"):
        if e.lote.costo_unitario is None:
            sin_costo += 1
        else:
            valor += e.cantidad * e.lote.costo_unitario
    salidas = MovimientoKardex.objects.filter(tipo__in=["SALIDA", "CONSUMO"], fecha__range=(desde, hasta),
                                              costo_unitario__isnull=False)
    costo_salidas = sum((m.cantidad * m.costo_unitario for m in salidas), CERO)
    dias = max((hasta - desde).days, 1)
    rotacion = round(costo_salidas / valor * Decimal(365) / dias, 2) if valor and costo_salidas else None
    ira = ConteoCiclico.ira(desde=desde)
    alertas = alertas_stock()
    caducan = Lote.objects.filter(estado="LIBERADO", fecha_caducidad__isnull=False,
                                  fecha_caducidad__lte=timezone.localdate() + timedelta(days=60),
                                  existencias__cantidad__gt=0).distinct()
    mermas = (MovimientoKardex.objects.filter(tipo="MERMA", fecha__range=(desde, hasta))
              .values("motivo_merma", "unidad").annotate(c=Sum("cantidad")).order_by("-c"))
    reorden = []
    for p in Producto.objects.filter(activo=True).select_related("categoria"):
        pr = punto_reorden(p)
        reorden.append({"producto": p, "stock": p.stock_total(), "disponible_venta": p.stock_disponible(), **pr})
    return {
        "indicadores": [
            ind("valor_inventario", "Valor del inventario en planta", round(valor, 2), "USD", None,
                Existencia.objects.filter(cantidad__gt=0).count()),
            ind("rotacion", "Rotación anualizada", rotacion, "veces/año",
                "Sin salidas valoradas en el periodo o inventario sin costo."),
            ind("dias_inventario", "Días de inventario", round(Decimal(365) / rotacion, 0) if rotacion else None, "días"),
            ind("ira", "Exactitud de inventario (IRA)", ira, "%", "No hay conteos físicos en el periodo."),
            ind("alertas", "Productos en alerta de reposición", len(alertas), ""),
            ind("por_caducar", "Lotes que caducan en 60 días", caducan.count(), ""),
        ],
        "alertas": alertas, "por_caducar": caducan, "mermas": list(mermas), "reorden": reorden,
        "existencias_sin_costo": sin_costo, "desde": desde, "hasta": hasta,
    }


# =============================================================================
# 4. Distribución
# =============================================================================
def distribucion(desde=None, hasta=None):
    desde, hasta = periodo(desde, hasta)
    entregados = list(Despacho.objects.filter(fecha_entrega_real__range=(desde, hasta))
                      .prefetch_related("pedidos").select_related("destino"))
    evaluables = [d for d in entregados if d.a_tiempo is not None]
    a_tiempo = sum(1 for d in evaluables if d.a_tiempo)
    con_costo = [d for d in entregados if d.costo_logistico is not None]
    con_km = [d for d in entregados if d.distancia_km is not None]
    km_rutas = sum((r.distancia_km for r in Ruta.objects.filter(fecha__range=(desde.date(), hasta.date()))
                    if r.distancia_km is not None), CERO)
    pedidos = Pedido.objects.filter(fecha_entrega__range=(desde, hasta))
    ciclos = [(p.fecha_entrega - p.creado).total_seconds() / 86400 for p in pedidos]
    km_total = sum((d.distancia_km for d in con_km), CERO) or km_rutas or None
    costo_total = sum((d.costo_logistico for d in con_costo), CERO)
    return {
        "indicadores": [
            ind("entregas_a_tiempo", "Entregas a tiempo", _pct(a_tiempo, len(evaluables)), "%",
                "No hay entregas registradas en el periodo.", len(evaluables)),
            ind("tiempo_ciclo", "Tiempo de ciclo del pedido", round(Decimal(statistics.mean(ciclos)), 1) if ciclos else None,
                "días", "Ningún pedido entregado en el periodo.", len(ciclos)),
            ind("costo_entrega", "Costo promedio por entrega",
                round(costo_total / len(con_costo), 2) if con_costo else None, "USD",
                "No se registró costo logístico en las entregas.", len(con_costo)),
            ind("distancia", "Distancia recorrida registrada", km_total, "km",
                "Sin distancias registradas (no hay GPS conectado: se anotan a mano).", len(con_km)),
            ind("costo_km", "Costo por km", round(costo_total / km_total, 3) if km_total and costo_total else None,
                "USD/km", "Se necesita costo y distancia registrados."),
            ind("despachos_pendientes", "Despachos por salir",
                Despacho.objects.filter(estado__in=["PREP", "LISTO"]).count(), ""),
        ],
        "cobertura": {"entregas": len(entregados), "con_costo": len(con_costo), "con_distancia": len(con_km)},
        "pendientes": Pedido.objects.filter(estado__in=["CONF", "RESERV", "PAGADO"]).select_related("cliente", "destino"),
        "desde": desde, "hasta": hasta,
    }


# =============================================================================
# 5. Ventas y demanda
# =============================================================================
def ventas(desde=None, hasta=None):
    desde, hasta = periodo(desde, hasta)
    vts = Venta.objects.filter(fecha__range=(desde, hasta), estado="EMITIDA")
    total = vts.aggregate(s=Sum("total"))["s"]
    n = vts.count()
    lineas = DetallePedido.objects.filter(pedido__creado__range=(desde, hasta)).exclude(pedido__estado="CANCEL")
    por_producto = (lineas.values("producto__codigo", "producto__nombre")
                    .annotate(unidades=Sum("cantidad"), monto=Sum(F("cantidad") * F("precio_unitario")))
                    .order_by("-monto"))
    por_canal = (vts.values("canal").annotate(monto=Sum("subtotal"), n=Count("id")).order_by("-monto"))
    por_tipo = (vts.values("cliente__tipo").annotate(monto=Sum("subtotal"), n=Count("id")).order_by("-monto"))
    por_mes = (lineas.annotate(mes=TruncMonth("pedido__creado")).values("mes", "producto__codigo")
               .annotate(unidades=Sum("cantidad")).order_by("mes", "producto__codigo"))
    pedidos_n = Pedido.objects.filter(creado__range=(desde, hasta)).exclude(estado="CANCEL").count()
    reclamos = Reclamo.objects.filter(fecha__range=(desde, hasta))
    return {
        "indicadores": [
            ind("ventas", "Ventas facturadas (con IVA)", total, "USD", "No hay ventas facturadas en el periodo.", n),
            ind("ticket", "Ticket promedio", round(total / n, 2) if n else None, "USD", None, n),
            ind("pedidos", "Pedidos recibidos", pedidos_n, ""),
            ind("pendientes", "Pedidos pendientes de entrega",
                Pedido.objects.filter(estado__in=["CONF", "RESERV", "PAGADO", "DESPACH"]).count(), ""),
            ind("tasa_reclamos", "Reclamos por cada 100 pedidos", _pct(reclamos.count(), pedidos_n), "",
                "Sin pedidos en el periodo.", pedidos_n),
            ind("devoluciones", "Devoluciones registradas", reclamos.filter(tipo="DEVOL").count(), ""),
        ],
        "por_producto": list(por_producto), "por_canal": list(por_canal), "por_tipo_cliente": list(por_tipo),
        "demanda_mensual": list(por_mes), "desde": desde, "hasta": hasta,
    }


# =============================================================================
# 6. Talento humano / actividad
# =============================================================================
def talento(desde=None, hasta=None):
    from ..models import PerfilUsuario
    desde, hasta = periodo(desde, hasta)
    User = get_user_model()
    aud = RegistroAuditoria.objects.filter(timestamp__range=(desde, hasta))
    return {
        "indicadores": [
            ind("usuarios_activos", "Usuarios internos activos",
                User.objects.filter(is_active=True).exclude(perfil__rol=Rol.CLIENTE).count(), ""),
            ind("acciones", "Acciones registradas", aud.count(), ""),
            ind("denegados", "Intentos denegados", aud.filter(accion="DENEGADO").count(), ""),
            ind("sobrescrituras", "Sobrescrituras administrativas", aud.filter(sobrescritura_admin=True).count(), ""),
            ind("login_ko", "Inicios de sesión fallidos", aud.filter(accion="LOGIN_KO").count(), ""),
            ind("asistente", "Acciones hechas por asistente", aud.filter(accion="ASISTENTE").count(), ""),
        ],
        "por_rol": list(PerfilUsuario.objects.values("rol").annotate(n=Count("id")).order_by("rol")),
        "por_usuario": list(aud.exclude(username="").values("username").annotate(
            n=Count("id"), denegados=Count("id", filter=Q(accion="DENEGADO"))).order_by("-n")[:20]),
        "por_modulo": list(aud.exclude(modulo="").values("modulo").annotate(n=Count("id")).order_by("-n")),
        "desde": desde, "hasta": hasta,
    }


# =============================================================================
# 7. Contabilidad
# =============================================================================
def contabilidad(desde=None, hasta=None):
    from .contabilidad import balance_comprobacion, conciliacion_inventario, estado_resultados
    desde, hasta = periodo(desde, hasta)
    bc = balance_comprobacion(desde, hasta)
    er = estado_resultados(desde, hasta)
    conc = conciliacion_inventario()
    margen = _pct(er["margen_bruto"], er["ventas_netas"]) if er["ventas_netas"] else None
    return {
        "indicadores": [
            ind("ventas_netas", "Ventas netas", er["ventas_netas"] if bc["filas"] else None, "USD"),
            ind("margen_bruto", "Margen bruto", margen, "%", "Sin ventas contabilizadas en el periodo."),
            ind("resultado", "Resultado del periodo", er["resultado"] if bc["filas"] else None, "USD"),
            ind("balance_cuadra", "Balance de comprobación cuadra", "Sí" if bc["cuadra"] else "No", ""),
            ind("conciliacion", "Inventario conciliado con contabilidad", "Sí" if conc["concilia"] else "No", ""),
        ],
        "balance": bc, "resultados": er, "conciliacion": conc, "desde": desde, "hasta": hasta,
    }


PANELES = {
    "ABAST": abastecimiento, "PROD": produccion, "INV": inventarios, "DIST": distribucion, "VENTAS": ventas,
    "RRHH": talento, "CONTA": contabilidad,
}


def resumen_kpis(modulo, desde=None, hasta=None):
    return PANELES[modulo](desde, hasta)["indicadores"]
