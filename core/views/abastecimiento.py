"""Módulo 1 · Abastecimiento y gestión de proveedores."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..forms import LineasCompraFormSet, OrdenCompraForm, RecepcionForm
from ..models import Estacion, Modulo, Nivel, OrdenCompra, Proveedor, UbicacionWMS
from ..permissions import modulo_requerido, puede, puede_editar_estacion
from ..services import abastecimiento as abast, analitica

M = Modulo.ABASTECIMIENTO


def _errores(request, e):
    messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))


@modulo_requerido(M, escritura=Nivel.CREAR)
def abastecimiento(request):
    qs = OrdenCompra.objects.select_related("proveedor").prefetch_related("detalles")
    estado = request.GET.get("estado")
    if estado == "PEND":
        qs = qs.filter(estado__in=["BORRADOR", "APROBADA", "PARCIAL"])
    elif estado:
        qs = qs.filter(estado=estado)
    if request.GET.get("proveedor"):
        qs = qs.filter(proveedor_id=request.GET["proveedor"])
    if request.GET.get("tipo"):
        qs = qs.filter(proveedor__tipo=request.GET["tipo"])

    form = OrdenCompraForm(request.POST or None, initial={"origen": request.GET.get("origen", "")})
    lineas = LineasCompraFormSet(request.POST or None, prefix="l",
                                 initial=[{"producto": request.GET.get("producto"), "cantidad": request.GET.get("cantidad")}]
                                 if request.GET.get("producto") else None)
    if request.method == "POST":
        if form.is_valid() and lineas.is_valid():
            datos = [(f["producto"], f["cantidad"], f["costo_unitario"]) for f in lineas.cleaned_data
                     if f.get("producto") and f.get("cantidad") and f.get("costo_unitario") is not None]
            try:
                oc = abast.crear_orden_compra(request.user, lineas=datos, **form.cleaned_data)
                messages.success(request, f"Orden {oc.codigo} creada en borrador. Debe aprobarse antes de recibir.")
                return redirect(oc.get_absolute_url())
            except (ValidationError, PermissionDenied) as e:
                _errores(request, e)
        else:
            messages.error(request, "Revise los datos de la orden de compra.")
    puede_crear = puede(request.user, M, Nivel.CREAR)
    if not puede_crear:
        form.bloquear()
        for f in lineas:
            f.bloquear()
    panel = analitica.abastecimiento()
    return render(request, "planta/abastecimiento.html", {
        "ocs": qs[:60], "estados": OrdenCompra.Estado.choices, "estado_sel": estado,
        "proveedores": Proveedor.objects.filter(activo=True).prefetch_related("insumos"),
        "necesidades": abast.necesidades_de_compra(), "form": form, "lineas": lineas, "puede_crear": puede_crear,
        "kpis": panel["indicadores"], "por_proveedor": panel["por_proveedor"]})


@modulo_requerido(M, escritura=Nivel.CREAR)
def oc_detalle(request, pk):
    oc = get_object_or_404(OrdenCompra.objects.select_related("proveedor", "creada_por", "aprobada_por"), pk=pk)
    puede_recibir = puede_editar_estacion(request.user, Estacion.RECEPCION) and puede(request.user, Modulo.INVENTARIOS,
                                                                                      Nivel.CREAR)
    formularios = []
    for d in oc.detalles.select_related("producto").prefetch_related("recepciones__lote"):
        f = RecepcionForm(prefix=f"r{d.pk}", initial={
            "cantidad_recibida": d.pendiente or None,
            "ubicacion": UbicacionWMS.objects.filter(zona=d.producto.zona_wms_default).first()})
        if not puede_recibir or oc.estado not in ("APROBADA", "PARCIAL"):
            f.bloquear()
        formularios.append((d, f))
    return render(request, "planta/oc_detalle.html", {
        "oc": oc, "lineas": formularios, "puede_recibir": puede_recibir,
        "puede_aprobar": puede(request.user, M, Nivel.AUTORIZAR),
        "es_tuberculo": any(d.producto.codigo.startswith("MP-TUB") for d, _ in formularios)})


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def oc_accion(request, pk):
    oc = get_object_or_404(OrdenCompra, pk=pk)
    accion = request.POST.get("accion")
    try:
        if accion == "aprobar":
            abast.aprobar_orden_compra(request.user, oc)
            messages.success(request, f"{oc.codigo} aprobada.")
        elif accion == "anular":
            abast.anular_orden_compra(request.user, oc, request.POST.get("motivo", ""))
            messages.warning(request, f"{oc.codigo} anulada.")
        elif accion == "recibir":
            d = oc.detalles.get(pk=request.POST["linea"])
            f = RecepcionForm(request.POST, prefix=f"r{d.pk}")
            if not f.is_valid():
                raise ValidationError(f.errors.as_text())
            c = f.cleaned_data
            rec = abast.recibir_linea(request.user, d, cantidad_recibida=c["cantidad_recibida"],
                                      cantidad_rechazada=c["cantidad_rechazada"] or 0, ubicacion=c["ubicacion"],
                                      inspeccion=f.inspeccion(), fecha_caducidad=c["fecha_caducidad"],
                                      observaciones=c["observaciones"])
            if rec.conforme:
                messages.success(request, f"Recepción {rec.codigo} registrada; lote {rec.lote.codigo if rec.lote else '—'} disponible.")
            else:
                messages.warning(request, f"Recepción {rec.codigo} con desviaciones: {'; '.join(rec.desviaciones)}. "
                                          f"El lote queda en cuarentena.")
    except (ValidationError, PermissionDenied) as e:
        _errores(request, e)
    return redirect(oc.get_absolute_url())


@modulo_requerido(M)
def proveedor_detalle(request, pk):
    p = get_object_or_404(Proveedor, pk=pk)
    fila = next((x for x in analitica.abastecimiento(desde=None)["por_proveedor"] if x["proveedor"].pk == p.pk), None)
    return render(request, "planta/proveedor_detalle.html", {
        "p": p, "kpi": fila, "ocs": p.ordenes_compra.order_by("-fecha_emision")[:30],
        "lotes": p.lotes.select_related("producto").order_by("-fecha_elaboracion")[:30]})
