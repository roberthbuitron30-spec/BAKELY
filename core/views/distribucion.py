"""Módulo 4 · Distribución y planificación de rutas."""
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..forms import DespachoForm, EntregaForm
from ..models import Despacho, Estacion, Lote, Modulo, Nivel, Pedido, Ruta, Vehiculo
from ..permissions import modulo_requerido, puede, puede_editar_estacion
from ..services import analitica, distribucion as dist, trazabilidad as traz

M = Modulo.DISTRIBUCION


def _errores(request, e):
    messages.error(request, "; ".join(getattr(e, "messages", [str(e)])))


@modulo_requerido(M, escritura=Nivel.CREAR)
def distribucion(request):
    qs = Despacho.objects.select_related("destino", "vehiculo", "ruta").prefetch_related("pedidos")
    estado = request.GET.get("estado")
    if estado:
        qs = qs.filter(estado=estado)
    if request.GET.get("vehiculo"):
        qs = qs.filter(vehiculo_id=request.GET["vehiculo"])
    panel = analitica.distribucion()
    reservados = Pedido.objects.filter(estado="RESERV").exclude(despachos__estado__in=["PREP", "LISTO", "ENVIADO"]) \
        .select_related("cliente", "destino").order_by("prioridad", "fecha_requerida")
    manana = timezone.localtime().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
    form = DespachoForm(request.POST or None, initial={"fecha_programada": manana.strftime("%Y-%m-%dT%H:%M")})
    puede_crear = puede(request.user, M, Nivel.CREAR)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        pedidos = list(reservados.filter(pk__in=request.POST.getlist("pedidos")))
        lineas = []
        for lote_id, cant in zip(request.POST.getlist("traslado_lote"), request.POST.getlist("traslado_cantidad")):
            if lote_id and cant:
                lote = Lote.objects.get(pk=lote_id)
                ex = lote.existencias.filter(cantidad__gt=0).order_by("-cantidad").first()
                lineas.append((lote, ex.ubicacion if ex else None, cant))
        try:
            desp = dist.crear_despacho(request.user, destino=d["destino"], fecha_programada=d["fecha_programada"],
                                       pedidos=pedidos, lineas=lineas, vehiculo=d["vehiculo"], conductor=d["conductor"],
                                       guia_remision=d["guia_remision"], prioridad=d["prioridad"])
            messages.success(request, f"Despacho {desp.codigo} creado. Haga el picking antes de confirmar la salida.")
            return redirect(desp.get_absolute_url())
        except (ValidationError, PermissionDenied) as e:
            _errores(request, e)
    if not puede_crear:
        form.bloquear()
    return render(request, "planta/distribucion.html", {
        "despachos": qs[:60], "estados": Despacho.Estado.choices, "estado_sel": estado, "reservados": reservados,
        "sin_reserva": Pedido.objects.filter(estado__in=["CONF", "PAGADO"]).select_related("cliente")[:20],
        "rutas": Ruta.objects.select_related("vehiculo").prefetch_related("despachos__destino")[:10],
        "vehiculos": Vehiculo.objects.filter(activo=True), "form": form, "puede_crear": puede_crear,
        "lotes_cedi": Lote.objects.filter(tipo="PT", estado="LIBERADO", existencias__cantidad__gt=0).distinct()
        .select_related("producto"),
        "por_rutear": Despacho.objects.filter(estado__in=["PREP", "LISTO"], ruta__isnull=True).select_related("destino"),
        "kpis": panel["indicadores"], "cobertura": panel["cobertura"]})


@modulo_requerido(M, escritura=Nivel.MODIFICAR)
def despacho_detalle(request, pk):
    d = get_object_or_404(Despacho.objects.select_related("destino", "vehiculo", "ruta"), pk=pk)
    puede_operar = puede(request.user, M, Nivel.MODIFICAR) and puede_editar_estacion(request.user, Estacion.ALMACEN)
    entrega = EntregaForm(initial={"distancia_km": d.destino.distancia_planta_km * 2 if d.destino and
                                   d.destino.distancia_planta_km else None})
    if not puede_operar:
        entrega.bloquear()
    return render(request, "planta/despacho_detalle.html", {
        "d": d, "detalles": d.detalles.select_related("lote__producto", "ubicacion_origen", "detalle_pedido__pedido"),
        "cajas": d.empaques.select_related("presentacion", "lote"),
        "contrato": d.payload_enviado or dist.construir_contrato_cedi(d), "puede_editar": puede_operar,
        "entrega_form": entrega, "asientos": d.asientos.all()})


@require_POST
@modulo_requerido(M, escritura=Nivel.MODIFICAR)
def despacho_accion(request, pk):
    d = get_object_or_404(Despacho, pk=pk)
    if not puede_editar_estacion(request.user, Estacion.ALMACEN):
        raise PermissionDenied("Solo Almacén/Despacho o Logística operan despachos.")
    accion = request.POST.get("accion")
    try:
        if accion == "pick":
            det = d.detalles.get(pk=request.POST["detalle"])
            det.pickeado = not det.pickeado
            det.save(update_fields=["pickeado"])
        elif accion == "escanear":
            caja = traz.registrar_escaneo_carga(request.user, d, request.POST.get("codigo", ""))
            messages.success(request, f"Caja {caja.codigo} cargada.")
        elif accion == "confirmar":
            dist.confirmar_despacho(request.user, d)
            messages.success(request, f"Salida de {d.codigo} confirmada ({d.get_estado_display()}).")
        elif accion == "entrega":
            f = EntregaForm(request.POST)
            if not f.is_valid():
                raise ValidationError(f.errors.as_text())
            dist.registrar_entrega(request.user, d, **f.cleaned_data)
            messages.success(request, f"Entrega registrada: {d.get_resultado_entrega_display()}.")
    except (ValidationError, PermissionDenied) as e:
        _errores(request, e)
    return redirect("core:despacho_detalle", pk=d.pk)


@require_POST
@modulo_requerido(M, escritura=Nivel.CREAR)
def ruta_crear(request):
    despachos = list(Despacho.objects.filter(pk__in=request.POST.getlist("despachos"), ruta__isnull=True))
    try:
        ruta = dist.crear_ruta(request.user, despachos=despachos,
                               vehiculo=Vehiculo.objects.filter(pk=request.POST.get("vehiculo") or None).first(),
                               km_inicio=request.POST.get("km_inicio") or None)
        messages.success(request, f"Ruta {ruta.codigo} creada con {len(despachos)} paradas.")
        return redirect("core:ruta_detalle", pk=ruta.pk)
    except (ValidationError, PermissionDenied) as e:
        _errores(request, e)
        return redirect("core:distribucion")


@modulo_requerido(M, escritura=Nivel.MODIFICAR)
def ruta_detalle(request, pk):
    ruta = get_object_or_404(Ruta.objects.select_related("vehiculo", "responsable"), pk=pk)
    if request.method == "POST":
        try:
            dist.cerrar_ruta(request.user, ruta, km_fin=request.POST.get("km_fin") or None)
            messages.success(request, f"Ruta {ruta.codigo} cerrada.")
        except (ValidationError, PermissionDenied) as e:
            _errores(request, e)
        return redirect("core:ruta_detalle", pk=ruta.pk)
    return render(request, "planta/ruta_detalle.html", {
        "ruta": ruta, "paradas": ruta.despachos.select_related("destino").prefetch_related("pedidos").order_by("orden_en_ruta")})
