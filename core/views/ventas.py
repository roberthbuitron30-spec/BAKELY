"""Módulo 5 · Gestión de clientes, pedidos y ventas."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..forms import LineasPedidoFormSet, PedidoForm, ReclamoForm
from ..models import Canal, Cliente, Modulo, Nivel, Pedido, Reclamo
from ..permissions import modulo_requerido, puede
from ..services import analitica, ventas as vtas

M = Modulo.VENTAS


def _errores(request, e):
    messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))


@modulo_requerido(M, escritura=Nivel.CREAR)
def ventas(request):
    qs = Pedido.objects.select_related("cliente", "destino")
    filtros = {k: request.GET.get(k) for k in ("estado", "canal", "cliente")}
    if filtros["estado"]:
        qs = qs.filter(estado=filtros["estado"])
    if filtros["canal"]:
        qs = qs.filter(canal=filtros["canal"])
    if filtros["cliente"]:
        qs = qs.filter(cliente_id=filtros["cliente"])
    form = PedidoForm(request.POST or None)
    lineas = LineasPedidoFormSet(request.POST or None, prefix="l")
    if request.method == "POST":
        if form.is_valid() and lineas.is_valid():
            d = form.cleaned_data
            items = [(f["producto"], f["cantidad"]) for f in lineas.cleaned_data if f.get("producto") and f.get("cantidad")]
            try:
                p = vtas.crear_pedido(request.user, cliente=d["cliente"], lineas=items, canal=d["canal"] or None,
                                      destino=d["destino"] or d["cliente"].destinos.first(),
                                      fecha_requerida=d["fecha_requerida"], prioridad=d["prioridad"])
                messages.success(request, f"Pedido {p.codigo} creado. Reserve stock para poder despacharlo.")
                return redirect(p.get_absolute_url())
            except (ValidationError, PermissionDenied) as e:
                _errores(request, e)
        else:
            messages.error(request, "Revise los datos del pedido.")
    puede_crear = puede(request.user, M, Nivel.CREAR)
    if not puede_crear:
        form.bloquear()
        for f in lineas:
            f.bloquear()
    panel = analitica.ventas()
    return render(request, "planta/ventas.html", {
        "pedidos": qs[:80], "estados": Pedido.Estado.choices, "canales": Canal.choices, "filtros": filtros,
        "clientes": Cliente.objects.filter(activo=True), "form": form, "lineas": lineas, "puede_crear": puede_crear,
        "reclamos": Reclamo.objects.select_related("cliente", "lote").exclude(estado__in=["RESUELTO", "RECHAZADO"])[:15],
        "kpis": panel["indicadores"], "por_producto": panel["por_producto"], "por_canal": panel["por_canal"],
        "por_tipo": panel["por_tipo_cliente"]})


@modulo_requerido(M, escritura=Nivel.MODIFICAR)
def pedido_detalle(request, pk):
    p = get_object_or_404(Pedido.objects.select_related("cliente", "destino", "vendedor"), pk=pk)
    return render(request, "planta/pedido_detalle.html", {
        "p": p, "detalles": p.detalles.select_related("producto").prefetch_related("reservas__lote", "reservas__ubicacion"),
        "despachos": p.despachos.select_related("destino"), "venta": getattr(p, "venta", None),
        "reclamos": p.reclamos.all(), "puede_modificar": puede(request.user, M, Nivel.MODIFICAR),
        "puede_facturar": puede(request.user, M, Nivel.AUTORIZAR)})


@require_POST
@modulo_requerido(M, escritura=Nivel.MODIFICAR)
def pedido_accion(request, pk):
    p = get_object_or_404(Pedido, pk=pk)
    accion = request.POST.get("accion")
    try:
        if accion == "reservar":
            vtas.reservar_pedido(request.user, p)
            messages.success(request, "Stock reservado (FEFO). El pedido ya puede despacharse.")
        elif accion == "cancelar":
            vtas.cancelar_pedido(request.user, p, request.POST.get("motivo", ""))
            messages.warning(request, "Pedido cancelado y reservas liberadas.")
        elif accion == "facturar":
            v = vtas.facturar_pedido(request.user, p)
            messages.success(request, f"Venta {v.numero} emitida por $ {v.total}.")
    except (ValidationError, PermissionDenied) as e:
        _errores(request, e)
    return redirect(p.get_absolute_url())


@modulo_requerido(M)
def cliente_detalle(request, pk):
    c = get_object_or_404(Cliente, pk=pk)
    return render(request, "planta/cliente_detalle.html", {"c": c, "h": vtas.historial_cliente(c)})


@modulo_requerido(M, escritura=Nivel.CREAR)
def reclamo_nuevo(request):
    form = ReclamoForm(request.POST or None, initial={"pedido": request.GET.get("pedido"), "lote": request.GET.get("lote")})
    if request.method == "POST" and form.is_valid():
        try:
            r = vtas.registrar_reclamo(request.user, **form.cleaned_data)
            messages.success(request, f"{r.codigo} registrado.")
            return redirect("core:reclamo_detalle", pk=r.pk)
        except (ValidationError, PermissionDenied) as e:
            _errores(request, e)
    return render(request, "planta/reclamo_form.html", {"form": form})


@modulo_requerido(M, escritura=Nivel.AUTORIZAR)
def reclamo_detalle(request, pk):
    r = get_object_or_404(Reclamo.objects.select_related("cliente", "pedido", "lote"), pk=pk)
    if request.method == "POST":
        try:
            if request.POST.get("accion") == "devolucion":
                vtas.procesar_devolucion(request.user, r, nota_credito=request.POST.get("nota_credito") == "1",
                                         resolucion=request.POST.get("resolucion", ""))
                messages.success(request, "Devolución procesada: reingreso a ZONA-MER y nota de crédito si correspondía.")
            elif request.POST.get("accion") == "cerrar":
                from django.utils import timezone
                r.estado, r.resolucion, r.fecha_cierre = request.POST.get("estado", "RESUELTO"), \
                    request.POST.get("resolucion", ""), timezone.now()
                r.save(update_fields=["estado", "resolucion", "fecha_cierre"])
                messages.success(request, "Reclamo cerrado.")
        except (ValidationError, PermissionDenied) as e:
            _errores(request, e)
        return redirect("core:reclamo_detalle", pk=r.pk)
    return render(request, "planta/reclamo_detalle.html", {"r": r, "asientos": r.asientos.all(),
                                                           "movimientos": r.movimientos.all()})
