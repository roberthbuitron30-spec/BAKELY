"""
Exportaciones (PDF, Excel, CSV, JSON). Reúnen datos del ORM y delegan el dibujo a reportes_render.
Cada descarga queda en la bitácora (acción EXPORTAR).
"""
import json
from datetime import datetime, time

from django.conf import settings
from django.db.models import Avg, Count, Max, Min, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from . import reportes_render as R
from .models import (
    AsientoContable, ConteoCiclico, CorteDestilacion, Despacho, Existencia, LecturaIoT, LineaAsiento, Lote, Modulo,
    MovimientoKardex, Nivel, OrdenProduccion, RegistroAuditoria,
)
from .permissions import modulo_requerido, personal_planta_requerido, puede
from .services import analitica
from .services import contabilidad as conta
from .services.auditoria import auditar
from .services.distribucion import construir_contrato_cedi

TIPOS = {"pdf": "application/pdf", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "csv": "text/csv; charset=utf-8", "json": "application/json; charset=utf-8"}


def _descarga(contenido, nombre, ext):
    resp = HttpResponse(contenido, content_type=TIPOS[ext])
    resp["Content-Disposition"] = f'attachment; filename="{nombre}.{ext}"'
    return resp


def _meta(request, url_traz=None):
    cfg = settings.BAKELY
    return {"institucion": cfg["INSTITUCION"], "planta": cfg["PLANTA_NOMBRE"],
            "url_trazabilidad": request.build_absolute_uri(url_traz) if url_traz else ""}


def _rango(request, defecto_mes=True):
    hoy = timezone.localdate()
    desde = request.GET.get("desde") or (hoy.replace(day=1).isoformat() if defecto_mes else None)
    hasta = request.GET.get("hasta") or hoy.isoformat()
    tz = timezone.get_current_timezone()
    d = timezone.make_aware(datetime.combine(datetime.fromisoformat(desde).date(), time.min), tz) if desde else None
    h = timezone.make_aware(datetime.combine(datetime.fromisoformat(hasta).date(), time.max), tz)
    return d, h, f"{desde or 'inicio'} a {hasta}"


def _fmt(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%d %H:%M") if dt else None


@personal_planta_requerido
def reportes(request):
    return render(request, "planta/reportes.html", {
        "lotes": Lote.objects.filter(tipo="PT").select_related("producto")[:40], "despachos": Despacho.objects.all()[:20],
        "ultimos_eventos": RegistroAuditoria.objects.all()[:15],
        "sobrescrituras": RegistroAuditoria.objects.filter(sobrescritura_admin=True).count(),
        "puede_auditoria": puede(request.user, Modulo.TALENTO, Nivel.VER),
        "puede_conta": puede(request.user, Modulo.CONTABILIDAD, Nivel.VER)})


# ---------------------------------------------------------------- eBR
def datos_ebr(request, lote: Lote):
    orden = lote.orden
    registros = (orden.registros.all() if orden else lote.registros.all()).select_related("registrado_por", "aprobado_por")
    cortes = CorteDestilacion.objects.filter(registro__in=registros).select_related("alambique")
    iot = []
    if orden:
        iot = (LecturaIoT.objects.filter(orden=orden).values("equipo__codigo", "variable", "origen")
               .annotate(mn=Min("valor"), mx=Max("valor"), pr=Avg("valor"), n=Count("id"),
                         al=Count("id", filter=Q(fuera_de_rango=True))))
    ok, _ = lote.puede_liberarse()
    firmas = [{"cargo": f"Aprobó {r.get_estacion_display()}", "nombre": r.aprobado_por.get_full_name() or r.aprobado_por.username,
               "fecha": _fmt(r.fecha_aprobacion)} for r in registros if r.aprobado_por][-2:]
    firmas.append({"cargo": "Director de Planta UPEC",
                   "nombre": lote.liberado_por.get_full_name() if lote.liberado_por else None,
                   "fecha": _fmt(lote.fecha_liberacion)})
    cajas = lote.empaques.exclude(estado="ANULADO")
    return {
        "meta": _meta(request, f"/trazabilidad/{lote.qr_token}/"),
        "conforme_global": (ok and all(r.conforme for r in registros)) if registros else None,
        "lote": {"codigo": lote.codigo, "producto": lote.producto.nombre, "sku": lote.producto.codigo,
                 "linea": lote.producto.get_linea_display(), "estado": lote.get_estado_display(),
                 "cantidad": lote.cantidad_inicial, "unidad": lote.unidad, "elaboracion": lote.fecha_elaboracion.isoformat(),
                 "caducidad": lote.fecha_caducidad.isoformat() if lote.fecha_caducidad else None, "abv": lote.abv_final,
                 "humedad": lote.humedad_final_pct, "cenizas": lote.cenizas_pct, "certificado": lote.certificado_inocuidad,
                 "costo": f"$ {lote.costo_unitario:.4f}" if lote.costo_unitario is not None else None,
                 "cajas": f"{cajas.count()} × {cajas.first().itf14}" if cajas.exists() else None,
                 "liberado_por": (lote.liberado_por.get_full_name() or lote.liberado_por.username) if lote.liberado_por else None,
                 "fecha_liberacion": _fmt(lote.fecha_liberacion)},
        "orden": {"codigo": orden.codigo, "equipo": orden.equipo.codigo if orden.equipo else None} if orden else {},
        "origenes": [{"lote": o.codigo, "producto": o.producto.nombre,
                      "proveedor": o.proveedor_ref.nombre if o.proveedor_ref else o.proveedor,
                      "procedencia": o.origen_geografico, "cantidad": f"{o.cantidad_inicial} {o.unidad}"}
                     for o in lote.lotes_origen.select_related("producto", "proveedor_ref")],
        "registros": [{"fecha": _fmt(r.fecha), "estacion": r.get_estacion_display(), "etapa": r.etapa, "control": r.control,
                       "variables": r.variables, "conforme": r.conforme, "desviaciones": r.desviaciones,
                       "registrado_por": r.registrado_por.get_full_name() or r.registrado_por.username,
                       "aprobado_por": r.aprobado_por.username if r.aprobado_por else ""} for r in registros],
        "cortes": [{"alambique": c.alambique.codigo, "carga_l": c.volumen_carga_l, "abv_carga": c.abv_carga,
                    "cabezas_l": c.cabezas_l, "corazon_l": c.corazon_l, "abv_corazon": c.abv_corazon, "colas_l": c.colas_l,
                    "metanol": c.metanol_mg_100ml_aa, "conforme": c.conforme, "motivos": c.motivos_no_conformidad}
                   for c in cortes],
        "iot_resumen": [{"equipo": i["equipo__codigo"], "variable": i["variable"], "origen": i["origen"],
                         "min": round(i["mn"], 2), "max": round(i["mx"], 2), "promedio": round(i["pr"], 2), "n": i["n"],
                         "alertas": i["al"]} for i in iot],
        "balance": orden.balance_materia() if orden else {}, "firmas": firmas,
    }


@modulo_requerido(Modulo.PRODUCCION)
def exportar_ebr_pdf(request, codigo):
    lote = get_object_or_404(Lote.objects.select_related("producto", "orden__equipo", "liberado_por"), codigo=codigo)
    pdf = R.pdf_ebr(datos_ebr(request, lote))
    auditar(request.user, "EXPORTAR", lote, detalle="Informe eBR PDF", modulo=Modulo.PRODUCCION)
    return _descarga(pdf, f"eBR_{lote.codigo}", "pdf")


# ---------------------------------------------------------------- Bitácora
@modulo_requerido(Modulo.TALENTO)
def exportar_auditoria(request, ext):
    if ext not in ("xlsx", "csv"):
        raise Http404
    d, h, periodo = _rango(request)
    qs = RegistroAuditoria.objects.filter(timestamp__range=(d, h))
    if request.GET.get("usuario"):
        qs = qs.filter(username=request.GET["usuario"])
    if request.GET.get("solo_sobrescrituras"):
        qs = qs.filter(sobrescritura_admin=True)
    filas = [{**r, "timestamp": _fmt(r["timestamp"])} for r in qs.values(
        "timestamp", "username", "rol", "estacion_usuario", "modulo", "accion", "modelo", "objeto_id", "objeto_repr",
        "estacion_objeto", "cambios", "sobrescritura_admin", "ip", "detalle")]
    auditar(request.user, "EXPORTAR", detalle=f"Bitácora {ext} {periodo} ({len(filas)} filas)", modulo=Modulo.TALENTO)
    return _descarga(R.xlsx_auditoria(filas) if ext == "xlsx" else R.csv_auditoria(filas),
                     f"bitacora_auditoria_{d:%Y%m%d}_{h:%Y%m%d}", ext)


# ---------------------------------------------------------------- Kardex
def datos_kardex(request):
    d, h, periodo = _rango(request)
    movs = (MovimientoKardex.objects.filter(fecha__range=(d, h))
            .select_related("lote__producto", "ubicacion_origen", "ubicacion_destino", "usuario", "recepcion", "despacho",
                            "pedido", "orden").order_by("fecha"))
    if request.GET.get("sku"):
        movs = movs.filter(lote__producto__codigo=request.GET["sku"])

    def documento(m):
        for attr in ("recepcion", "orden", "despacho", "pedido", "reclamo"):
            obj = getattr(m, attr, None)
            if obj:
                return getattr(obj, "codigo", str(obj))
        return m.referencia

    ordenes = OrdenProduccion.objects.filter(Q(fecha_inicio__range=(d, h)) | Q(fecha_cierre__range=(d, h))).select_related("producto")
    hoy = timezone.localdate()
    return {
        "meta": _meta(request), "periodo": periodo,
        "movimientos": [{"fecha": _fmt(m.fecha), "tipo": m.get_tipo_display(), "sku": m.lote.producto.codigo,
                         "producto": m.lote.producto.nombre, "lote": m.lote.codigo, "cantidad": m.cantidad,
                         "signo": {1: "+", -1: "-", 0: "="}[m.signo], "unidad": m.unidad, "costo": m.costo_unitario,
                         "origen": m.ubicacion_origen.codigo if m.ubicacion_origen else None,
                         "destino": m.ubicacion_destino.codigo if m.ubicacion_destino else None, "saldo": m.saldo_lote,
                         "referencia": documento(m), "usuario": m.usuario.username, "estacion": m.estacion} for m in movs],
        "rendimiento": [{"orden": o.codigo, "producto": o.producto.nombre, "linea": o.linea, **o.balance_materia()}
                        for o in ordenes],
        "mermas": [{"motivo": dict(MovimientoKardex.MotivoMerma.choices).get(x["motivo_merma"], x["motivo_merma"]),
                    "cantidad": x["c"], "unidad": x["unidad"]}
                   for x in movs.filter(tipo="MERMA").values("motivo_merma", "unidad").annotate(c=Sum("cantidad"))],
        "existencias": [{"zona": e.ubicacion.zona, "ubicacion": e.ubicacion.codigo, "sku": e.lote.producto.codigo,
                         "lote": e.lote.codigo, "cantidad": e.cantidad, "unidad": e.lote.unidad,
                         "costo": e.lote.costo_unitario,
                         "caducidad": e.lote.fecha_caducidad.isoformat() if e.lote.fecha_caducidad else None,
                         "dias": (e.lote.fecha_caducidad - hoy).days if e.lote.fecha_caducidad else None,
                         "estado": e.lote.estado}
                        for e in Existencia.objects.filter(cantidad__gt=0).select_related("lote__producto", "ubicacion")],
        "conteos": [{"fecha": _fmt(c.fecha), "ubicacion": c.ubicacion.codigo, "lote": c.lote.codigo,
                     "sistema": c.cantidad_sistema, "fisico": c.cantidad_fisica}
                    for c in ConteoCiclico.objects.filter(fecha__range=(d, h)).select_related("ubicacion", "lote")],
        "ira": ConteoCiclico.ira(desde=d),
    }


@modulo_requerido(Modulo.INVENTARIOS)
def exportar_kardex(request, ext):
    if ext not in ("xlsx", "pdf"):
        raise Http404
    datos = datos_kardex(request)
    auditar(request.user, "EXPORTAR", detalle=f"Kardex {ext} {datos['periodo']}", modulo=Modulo.INVENTARIOS)
    return _descarga(R.xlsx_kardex(datos) if ext == "xlsx" else R.pdf_kardex(datos),
                     f"kardex_{timezone.localdate():%Y%m%d}", ext)


# ---------------------------------------------------------------- Manifiesto
@modulo_requerido(Modulo.DISTRIBUCION)
def exportar_manifiesto(request, pk, ext):
    if ext not in ("pdf", "json"):
        raise Http404
    d = get_object_or_404(Despacho, pk=pk)
    contrato = d.payload_enviado or construir_contrato_cedi(d)
    auditar(request.user, "EXPORTAR", d, detalle=f"Manifiesto {ext}", modulo=Modulo.DISTRIBUCION)
    if ext == "json":
        return _descarga(json.dumps(contrato, ensure_ascii=False, indent=2, default=str), f"despacho_{d.codigo}", "json")
    return _descarga(R.pdf_manifiesto(contrato, _meta(request)), f"manifiesto_{d.codigo}", "pdf")


# ---------------------------------------------------------------- Analítica
def _tablas_analitica(codigo, datos):
    t = {}
    if codigo == "ABAST":
        t["Proveedores"] = (["Proveedor", "Tipo", "Recepciones", "A tiempo %", "Lead time (días)", "Rechazo %", "Monto USD",
                             "OC abiertas"],
                            [[x["proveedor"].nombre, x["proveedor"].tipo, x["recepciones"], x["a_tiempo_pct"],
                              x["lead_time"], x["rechazo_pct"], x["monto"], x["ocs_abiertas"]] for x in datos["por_proveedor"]])
    elif codigo == "PROD":
        t["Órdenes"] = (["Orden", "Producto", "Planificado", "Ejecutado", "Cumplimiento %", "Rendimiento %", "Merma %",
                         "Recup. alcohol %", "Observación"],
                        [[x["orden"].codigo, x["orden"].producto.nombre, x["planificado"], x["ejecutado"],
                          x["cumplimiento_pct"], x["rendimiento_pct"], x["merma_pct"], x["recuperacion_corazon_pct"],
                          x["motivo"] or ""] for x in datos["ordenes"]])
    elif codigo == "INV":
        t["Reposición"] = (["Producto", "Stock", "Disponible venta", "Punto de reorden", "Stock seguridad", "Método / motivo"],
                           [[x["producto"].nombre, x["stock"], x["disponible_venta"], x.get("valor"),
                             x.get("stock_seguridad"), x.get("metodo") or x.get("motivo")] for x in datos["reorden"]])
    elif codigo == "VENTAS":
        t["Ventas por producto"] = (["SKU", "Producto", "Unidades", "Monto"],
                                    [[x["producto__codigo"], x["producto__nombre"], x["unidades"], x["monto"]]
                                     for x in datos["por_producto"]])
        t["Demanda mensual"] = (["Mes", "SKU", "Unidades"],
                                [[x["mes"].strftime("%Y-%m") if x["mes"] else "", x["producto__codigo"], x["unidades"]]
                                 for x in datos["demanda_mensual"]])
    elif codigo == "RRHH":
        t["Actividad"] = (["Usuario", "Acciones", "Denegados"],
                          [[x["username"], x["n"], x["denegados"]] for x in datos["por_usuario"]])
    return t


@personal_planta_requerido
def exportar_analitica(request):
    d, h, periodo = _rango(request, defecto_mes=False)
    paneles = []
    for codigo, nombre in Modulo.choices:
        if codigo in analitica.PANELES and puede(request.user, codigo, Nivel.VER):
            datos = analitica.PANELES[codigo](d, h)
            paneles.append({"nombre": nombre, "indicadores": datos["indicadores"], "tablas": _tablas_analitica(codigo, datos)})
    auditar(request.user, "EXPORTAR", detalle=f"Analítica xlsx {periodo}")
    return _descarga(R.xlsx_analitica(paneles, periodo), f"analitica_bakely_{timezone.localdate():%Y%m%d}", "xlsx")


@modulo_requerido(Modulo.CONTABILIDAD)
def exportar_libro_diario(request):
    d, h, periodo = _rango(request)
    lineas = (LineaAsiento.objects.filter(asiento__anulado=False, asiento__fecha__range=(d, h))
              .select_related("asiento", "cuenta").order_by("asiento__fecha", "asiento__numero", "id"))
    bc = conta.balance_comprobacion(d, h)
    conc = conta.conciliacion_inventario()
    datos = {
        "lineas": [[l.asiento.numero, _fmt(l.asiento.fecha), l.asiento.get_origen_display(), l.asiento.descripcion,
                    l.cuenta.codigo, l.cuenta.nombre, l.debe, l.haber, l.detalle] for l in lineas],
        "balance": [[f["codigo"], f["nombre"], f["tipo"], f["debe"], f["haber"], f["saldo_deudor"], f["saldo_acreedor"]]
                    for f in bc["filas"]],
        "conciliacion": [[f["cuenta"], f["nombre"], f["contable"], f["inventario"], f["diferencia"],
                          "SÍ" if f["concilia"] else "NO"] for f in conc["filas"]],
    }
    auditar(request.user, "EXPORTAR", detalle=f"Libro diario {periodo}", modulo=Modulo.CONTABILIDAD)
    return _descarga(R.xlsx_libro_diario(datos), f"libro_diario_{d:%Y%m%d}_{h:%Y%m%d}", "xlsx")
