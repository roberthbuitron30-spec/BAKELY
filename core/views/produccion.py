"""Módulo 2 · Producción y control del proceso + tablero de planta."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..forms import (
    CajasForm, ConsumoForm, CorteDestilacionForm, OrdenProduccionForm, ProduccionForm, RegistroEtapaForm,
)
from ..models import (
    Equipo, Estacion, Existencia, Lote, Modulo, Nivel, OrdenProduccion, RegistroEtapa, UbicacionWMS, Zona,
)
from ..permissions import estacion_de, modulo_requerido, personal_planta_requerido, puede, puede_editar_estacion
from ..services import analitica, produccion as prod, trazabilidad as traz
from ..services.auditoria import auditar
from ..services.etiquetas import pdf_etiquetas_cajas, pdf_etiquetas_unidades
from ..services.inventario import alertas_stock
from .publico import contadores_publicos

M = Modulo.PRODUCCION


def _errores(request, e):
    messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))


@personal_planta_requerido
def planta_dashboard(request):
    """Tablero de planta: equipos en vivo + estado de cada módulo del ERP visible para el usuario."""
    tarjetas, alertas = [], []
    for eq in Equipo.objects.select_related("ubicacion"):
        lect = {v: eq.ultima_lectura(v) for v in (eq.limites.keys() or [])}
        alertas += [l for l in lect.values() if l and l.fuera_de_rango]
        tarjetas.append({"eq": eq, "lecturas": lect, "editable": puede_editar_estacion(request.user, eq.estacion),
                         "origen": next((l.get_origen_display() for l in lect.values() if l), None)})
    tarjetas.sort(key=lambda t: ({"ALERTA": 0, "OPERANDO": 1}.get(t["eq"].estado, 2), t["eq"].codigo))
    pendientes = {}
    u = request.user
    if puede(u, Modulo.ABASTECIMIENTO):
        from ..models import OrdenCompra
        pendientes["ABAST"] = OrdenCompra.objects.filter(estado__in=["BORRADOR", "APROBADA", "PARCIAL"]).count()
    if puede(u, Modulo.VENTAS):
        from ..models import Pedido
        pendientes["VENTAS"] = Pedido.objects.filter(estado__in=["CONF", "RESERV", "PAGADO"]).count()
    if puede(u, Modulo.DISTRIBUCION):
        from ..models import Despacho
        pendientes["DIST"] = Despacho.objects.filter(estado__in=["PREP", "LISTO", "ENVIADO"]).count()
    return render(request, "planta/dashboard.html", {
        "tarjetas": tarjetas, "alertas": alertas,
        "ordenes": OrdenProduccion.objects.filter(estado__in=["PLAN", "PROC", "PAUSA"]).select_related("producto", "equipo")[:12],
        "stock_zonas": (Existencia.objects.filter(cantidad__gt=0).values("ubicacion__zona")
                        .annotate(lotes=Count("lote", distinct=True), total=Sum("cantidad")).order_by("ubicacion__zona")),
        "zonas": dict(Zona.choices), "estaciones": Estacion.choices,
        "lotes_cuarentena": Lote.objects.filter(estado="CUARENTENA").count(),
        "alertas_stock": alertas_stock() if puede(u, Modulo.INVENTARIOS) else [],
        "pendientes": pendientes, "contadores": contadores_publicos(),
        "sensores_verificados": Equipo.objects.filter(sensor_verificado=True).count(),
    })


@personal_planta_requerido
def planta_estado_json(request):
    data = []
    for eq in Equipo.objects.all():
        vars_ = {}
        for v in eq.limites.keys():
            l = eq.ultima_lectura(v)
            if l:
                vars_[v] = {"valor": float(l.valor), "alerta": l.fuera_de_rango, "ts": l.timestamp.isoformat(),
                            "origen": l.origen}
        data.append({"codigo": eq.codigo, "estado": eq.estado, "llenado": eq.porcentaje_llenado, "limites": eq.limites,
                     "lecturas": vars_})
    return JsonResponse({"equipos": data})


@modulo_requerido(M, escritura=Nivel.AUTORIZAR)
def ordenes(request):
    qs = OrdenProduccion.objects.select_related("producto", "equipo", "responsable")
    for campo in ("linea", "estado"):
        if request.GET.get(campo):
            qs = qs.filter(**{campo: request.GET[campo]})
    form = OrdenProduccionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
           datos = dict(form.cleaned_data)
           fecha_fin_planificada = datos.pop("fecha_fin_planificada", None)
           op = prod.crear_orden(request.user, **datos)
           messages.success(request, f"Orden {op.codigo} planificada.")
           return redirect(op.get_absolute_url())
        except (ValidationError, PermissionDenied) as e:
            _errores(request, e)
    if not puede(request.user, M, Nivel.AUTORIZAR):
        form.bloquear()
    return render(request, "planta/ordenes.html", {
        "ordenes": qs[:100], "form": form, "estados": OrdenProduccion.Estado.choices,
        "plan": prod.plan_vs_ejecutado(), "kpis": analitica.resumen_kpis("PROD"),
        "puede_planificar": puede(request.user, M, Nivel.AUTORIZAR)})


@modulo_requerido(M)
def orden_detalle(request, pk):
    orden = get_object_or_404(OrdenProduccion.objects.select_related("producto", "equipo"), pk=pk)
    mi_est = estacion_de(request.user)
    form = RegistroEtapaForm(initial={"estacion": mi_est or orden.etapa_actual, "equipo": orden.equipo})
    corte_form = CorteDestilacionForm(initial={"alambique": orden.equipo if orden.equipo and orden.equipo.tipo == "ALAMBIQUE" else None})
    puede_registrar = puede(request.user, M, Nivel.CREAR) and (bool(mi_est) or puede(request.user, M, Nivel.AUTORIZAR))
    puede_mover = puede(request.user, Modulo.INVENTARIOS, Nivel.CREAR)
    if not puede_registrar:
        form.bloquear()
    if not puede_editar_estacion(request.user, Estacion.DESTILACION):
        corte_form.bloquear()
    consumo_form, prod_form = ConsumoForm(orden=orden), ProduccionForm(initial={
        "ubicacion": UbicacionWMS.objects.filter(zona=orden.producto.zona_wms_default or Zona.ALM_SECOS).first()})
    if not puede_mover:
        consumo_form.bloquear()
        prod_form.bloquear()
    serie = {}
    for l in orden.lecturas.order_by("timestamp")[:500]:
        serie.setdefault(l.variable, []).append([l.timestamp.isoformat(), float(l.valor)])
    return render(request, "planta/orden_detalle.html", {
        "orden": orden, "registros": orden.registros.select_related("registrado_por", "equipo", "lote", "aprobado_por"),
        "balance": orden.balance_materia(), "lotes": orden.lotes.all(), "form": form, "corte_form": corte_form,
        "consumo_form": consumo_form, "prod_form": prod_form, "puede_registrar": puede_registrar,
        "puede_mover": puede_mover, "puede_pcc1": puede_editar_estacion(request.user, Estacion.DESTILACION),
        "serie_iot": serie, "requerimientos": orden.requerimientos(),
        "movimientos": orden.movimientos.select_related("lote__producto", "usuario")[:40],
        "origenes_lecturas": dict(orden.lecturas.values_list("origen").annotate(n=Count("id")))})


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def registrar_etapa(request, pk):
    orden = get_object_or_404(OrdenProduccion, pk=pk)
    form = RegistroEtapaForm(request.POST)
    if not form.is_valid():
        messages.error(request, form.errors.as_text())
        return redirect(orden.get_absolute_url())
    d = form.cleaned_data
    corte = None
    if d["control"] == "PCC-1":
        cf = CorteDestilacionForm(request.POST)
        if not cf.is_valid():
            messages.error(request, "PCC-1: " + cf.errors.as_text())
            return redirect(orden.get_absolute_url())
        corte = cf.cleaned_data
    try:
        reg = prod.registrar_etapa(request.user, orden, estacion=d["estacion"], etapa=d["etapa"], control=d["control"],
                                   variables=d["variables_texto"], equipo=d["equipo"], lote=d["lote"],
                                   cantidad_entrada=d["cantidad_entrada"], cantidad_salida=d["cantidad_salida"],
                                   merma=d["merma"], observaciones=d["observaciones"], corte=corte)
    except ValidationError as e:
        _errores(request, e)
        return redirect(orden.get_absolute_url())
    if reg.conforme:
        messages.success(request, f"Etapa «{reg.etapa}» registrada y CONFORME.")
    else:
        messages.warning(request, "Registro guardado con DESVIACIONES: " + "; ".join(reg.desviaciones))
    return redirect(orden.get_absolute_url())


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def orden_movimiento(request, pk):
    """Consumo de insumos o ingreso de producción desde la orden."""
    orden = get_object_or_404(OrdenProduccion, pk=pk)
    try:
        if request.POST.get("accion") == "consumir":
            f = ConsumoForm(request.POST, orden=orden)
            if not f.is_valid():
                raise ValidationError(f.errors.as_text())
            prod.consumir_insumo(request.user, orden, **f.cleaned_data)
            messages.success(request, "Consumo registrado en Kardex.")
        else:
            f = ProduccionForm(request.POST)
            if not f.is_valid():
                raise ValidationError(f.errors.as_text())
            lote, _ = prod.registrar_produccion(request.user, orden, **f.cleaned_data)
            messages.success(request, f"Ingreso de producción registrado en el lote {lote.codigo}.")
    except (ValidationError, PermissionDenied) as e:
        _errores(request, e)
    return redirect(orden.get_absolute_url())


@require_POST
@modulo_requerido(M, escritura=Nivel.AUTORIZAR)
def aprobar_registro(request, pk):
    from django.utils import timezone
    reg = get_object_or_404(RegistroEtapa, pk=pk)
    reg.aprobado_por, reg.fecha_aprobacion = request.user, timezone.now()
    reg.save(update_fields=["aprobado_por", "fecha_aprobacion"])
    auditar(request.user, "AUTORIZAR", reg, detalle="Aprobación de registro eBR", modulo=M)
    return redirect(reg.orden.get_absolute_url())


@modulo_requerido(M)
def lote_detalle(request, codigo):
    lote = get_object_or_404(Lote.objects.select_related("producto", "orden", "proveedor_ref"), codigo=codigo)
    ok, motivos = lote.puede_liberarse()
    cajas_form = CajasForm(lote=lote)
    puede_cajas = puede_editar_estacion(request.user, Estacion.ENVASADO) and puede(request.user, M, Nivel.CREAR)
    if not puede_cajas:
        cajas_form.bloquear()
    return render(request, "planta/lote_detalle.html", {
        "lote": lote, "liberable": ok, "motivos": motivos, "puede_liberar": puede(request.user, M, Nivel.AUTORIZAR),
        "existencias": lote.existencias.select_related("ubicacion").filter(cantidad__gt=0),
        "movimientos": lote.movimientos.select_related("usuario")[:50], "unidades": lote.unidades.all()[:12],
        "total_unidades": lote.unidades.count(), "cajas": lote.empaques.select_related("presentacion", "despacho"),
        "cajas_form": cajas_form, "puede_cajas": puede_cajas, "registros": lote.registros.all(),
        "recepcion": getattr(lote, "recepcion", None)})


@require_POST
@modulo_requerido(M, escritura=Nivel.AUTORIZAR)
def lote_liberar(request, codigo):
    lote = get_object_or_404(Lote, codigo=codigo)
    accion = request.POST.get("accion", "liberar")
    try:
        if accion == "liberar":
            prod.liberar_lote(request.user, lote, forzar=request.POST.get("forzar") == "1",
                              motivo=request.POST.get("motivo", ""))
            messages.success(request, f"Lote {lote.codigo} LIBERADO.")
        else:
            prod.retener_lote(request.user, lote, request.POST.get("motivo", "Sin motivo"), rechazar=accion == "rechazar")
            messages.warning(request, f"Lote {lote.codigo} {lote.get_estado_display()}.")
    except ValidationError as e:
        messages.error(request, "No liberable: " + "; ".join(e.messages))
    return redirect(lote.get_absolute_url())


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def lote_cajas(request, codigo):
    lote = get_object_or_404(Lote, codigo=codigo)
    f = CajasForm(request.POST, lote=lote)
    try:
        if not f.is_valid():
            raise ValidationError(f.errors.as_text())
        cajas = traz.armar_empaques(request.user, lote=lote, **f.cleaned_data)
        messages.success(request, f"{len(cajas)} cajas ITF-14 armadas.")
    except (ValidationError, PermissionDenied) as e:
        _errores(request, e)
    return redirect(lote.get_absolute_url())


@modulo_requerido(Modulo.TRAZABILIDAD)
def lote_etiquetas(request, codigo, tipo):
    lote = get_object_or_404(Lote, codigo=codigo)
    base = request.build_absolute_uri("/").rstrip("/")
    if tipo == "cajas":
        pdf = pdf_etiquetas_cajas(list(lote.empaques.exclude(estado="ANULADO").select_related("presentacion")), base)
    else:
        pdf = pdf_etiquetas_unidades(list(lote.unidades.select_related("lote__producto")), base)
    auditar(request.user, "EXPORTAR", lote, detalle=f"Etiquetas {tipo}", modulo=Modulo.TRAZABILIDAD)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="etiquetas_{tipo}_{lote.codigo}.pdf"'
    return resp
