"""Módulo 3 · Gestión de inventarios (existencias, Kardex, conteos, reposición y mapa WMS)."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..forms import ConteoForm, MovimientoForm
from ..models import (
    ConteoCiclico, Estacion, Existencia, Lote, Modulo, MovimientoKardex, Nivel, Producto, UbicacionWMS, Zona,
)
from ..permissions import modulo_requerido, puede, puede_editar_estacion
from ..services import analitica
from ..services import inventario as inv

M = Modulo.INVENTARIOS


@modulo_requerido(M, escritura=Nivel.CREAR)
def inventarios(request):
    qs = Existencia.objects.filter(cantidad__gt=0).select_related("lote__producto", "ubicacion")
    zona, q, estado = request.GET.get("zona"), request.GET.get("q", "").strip(), request.GET.get("estado")
    if zona:
        qs = qs.filter(ubicacion__zona=zona)
    if q:
        qs = qs.filter(Q(lote__codigo__icontains=q) | Q(lote__producto__nombre__icontains=q) |
                       Q(lote__producto__codigo__icontains=q))
    if estado:
        qs = qs.filter(lote__estado=estado)
    panel = analitica.inventarios()
    conteo_form = ConteoForm()
    if not puede(request.user, M, Nivel.CREAR):
        conteo_form.bloquear()
    return render(request, "planta/inventarios.html", {
        "existencias": qs.order_by("lote__producto__codigo", "lote__fecha_caducidad")[:200], "zonas": Zona.choices,
        "zona_sel": zona, "q": q, "estado_sel": estado, "estados": Lote.Estado.choices,
        "kpis": panel["indicadores"], "alertas": panel["alertas"], "por_caducar": panel["por_caducar"],
        "reorden": panel["reorden"], "mermas": panel["mermas"],
        "conteos": ConteoCiclico.objects.select_related("lote", "ubicacion", "usuario")[:20],
        "conteo_form": conteo_form, "puede_autorizar": puede(request.user, M, Nivel.AUTORIZAR),
        "kardex": MovimientoKardex.objects.select_related("lote__producto", "usuario")[:25]})


@modulo_requerido(M, escritura=Nivel.CREAR)
def wms(request):
    """Mapa físico de ubicaciones y movimientos internos (transferencias, mermas, ajustes)."""
    zona = request.GET.get("zona")
    ubicaciones = UbicacionWMS.objects.filter(activa=True).prefetch_related("existencias__lote__producto")
    if zona:
        ubicaciones = ubicaciones.filter(zona=zona)
    mov_form = MovimientoForm()
    puede_mover = puede(request.user, M, Nivel.CREAR) and puede_editar_estacion(request.user, Estacion.ALMACEN)
    if not puede_mover:
        mov_form.bloquear()
    return render(request, "planta/wms.html", {"ubicaciones": ubicaciones, "zonas": Zona.choices, "zona_sel": zona,
                                               "mov_form": mov_form, "puede_mover": puede_mover})


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def wms_movimiento(request):
    form = MovimientoForm(request.POST)
    if not form.is_valid():
        messages.error(request, f"Movimiento inválido: {form.errors.as_text()}")
        return redirect("core:wms")
    d = form.cleaned_data
    try:
        extra = {}
        if d["tipo"] == MovimientoKardex.Tipo.AJUSTE:
            extra = {"autorizado_por": request.user}
        inv.registrar_movimiento(user=request.user, tipo=d["tipo"], lote=d["lote"], cantidad=d["cantidad"],
                                 ubicacion_origen=d.get("ubicacion_origen"), ubicacion_destino=d.get("ubicacion_destino"),
                                 motivo_merma=d.get("motivo_merma") or "", referencia=d.get("referencia") or "", **extra)
        messages.success(request, "Movimiento registrado en Kardex.")
    except (ValidationError, PermissionDenied) as e:
        messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))
    return redirect("core:wms")


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def conteo_registrar(request):
    f = ConteoForm(request.POST)
    try:
        if not f.is_valid():
            raise ValidationError(f.errors.as_text())
        c = inv.registrar_conteo(request.user, **f.cleaned_data)
        messages.success(request, "Conteo coincide con el sistema." if c.exacto else
                         f"Conteo registrado con diferencia de {c.diferencia}. Requiere ajuste autorizado.")
    except (ValidationError, PermissionDenied) as e:
        messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))
    return redirect("core:inventarios")


@require_POST
@modulo_requerido(M, escritura=Nivel.AUTORIZAR)
def conteo_ajustar(request, pk):
    try:
        inv.ajustar_por_conteo(request.user, get_object_or_404(ConteoCiclico, pk=pk))
        messages.success(request, "Inventario ajustado al conteo físico (con asiento contable).")
    except (ValidationError, PermissionDenied) as e:
        messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))
    return redirect("core:inventarios")


@modulo_requerido(M)
def picking_sugerido(request, codigo):
    p = get_object_or_404(Producto, codigo=codigo)
    plan, faltante = inv.sugerir_picking(p, request.GET.get("cantidad", "0") or "0")
    return JsonResponse({"sku": p.codigo, "regla": p.regla_rotacion, "faltante": float(faltante),
                         "plan": [{"lote": x["lote"].codigo, "ubicacion": x["ubicacion"].codigo,
                                   "cantidad": float(x["cantidad"]),
                                   "caduca": x["caduca"].isoformat() if x["caduca"] else None} for x in plan]})
