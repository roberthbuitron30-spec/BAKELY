"""
Módulo 1 · Abastecimiento y gestión de proveedores

Flujo: necesidad detectada → orden de compra (borrador) → aprobación → recepción con inspección
→ lote de materia prima en cuarentena + entrada a Kardex valorada + asiento de compra.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from ..models import (
    Categoria, DetalleOrdenCompra, Estacion, Lote, Modulo, Nivel, OrdenCompra, OrdenProduccion, Producto,
    RecepcionCompra, evaluar_especificacion,
)
from .auditoria import auditar, crear_con_codigo, siguiente_codigo, atomico

CERO = Decimal("0")


@atomico
def crear_orden_compra(user, *, proveedor, lineas, fecha_entrega_prometida, origen="", observaciones="",
                       fecha_emision=None):
    """lineas: [(producto, cantidad, costo_unitario)]"""
    from ..permissions import exigir
    exigir(user, Modulo.ABASTECIMIENTO, Nivel.CREAR, "Crear orden de compra")
    if not lineas:
        raise ValidationError("La orden de compra necesita al menos una línea.")
    oc = crear_con_codigo(OrdenCompra, "OC", proveedor=proveedor, fecha_entrega_prometida=fecha_entrega_prometida,
                          creada_por=user, origen=origen, observaciones=observaciones,
                          fecha_emision=fecha_emision or timezone.localdate())
    for producto, cantidad, costo in lineas:
        if Decimal(str(cantidad)) <= 0:
            raise ValidationError(f"Cantidad inválida para {producto.codigo}.")
        DetalleOrdenCompra.objects.create(orden=oc, producto=producto, cantidad=cantidad, costo_unitario=costo)
    auditar(user, "CREAR", oc, detalle=f"OC {oc.codigo} por {oc.total}", modulo=Modulo.ABASTECIMIENTO)
    return oc


@atomico
def aprobar_orden_compra(user, oc: OrdenCompra):
    from ..permissions import exigir
    exigir(user, Modulo.ABASTECIMIENTO, Nivel.AUTORIZAR, "Aprobar orden de compra")
    if oc.estado != OrdenCompra.Estado.BORRADOR:
        raise ValidationError("Solo se aprueban órdenes en borrador.")
    oc.estado, oc.aprobada_por = OrdenCompra.Estado.APROBADA, user
    oc.fecha_aprobacion = timezone.now()
    oc.save(update_fields=["estado", "aprobada_por", "fecha_aprobacion"])
    auditar(user, "AUTORIZAR", oc, cambios={"estado": ["BORRADOR", "APROBADA"]}, modulo=Modulo.ABASTECIMIENTO)
    return oc


@atomico
def anular_orden_compra(user, oc: OrdenCompra, motivo):
    from ..permissions import exigir
    exigir(user, Modulo.ABASTECIMIENTO, Nivel.AUTORIZAR, "Anular orden de compra")
    if oc.detalles.filter(cantidad_recibida__gt=0).exists():
        raise ValidationError("La OC ya tiene recepciones; ciérrela en lugar de anularla.")
    antes = oc.estado
    oc.estado = OrdenCompra.Estado.ANULADA
    oc.observaciones = (oc.observaciones + f"\nAnulada: {motivo}").strip()
    oc.save(update_fields=["estado", "observaciones"])
    auditar(user, "EDITAR", oc, cambios={"estado": [antes, "ANULADA"]}, detalle=motivo, modulo=Modulo.ABASTECIMIENTO)


@atomico
def recibir_linea(user, linea: DetalleOrdenCompra, *, cantidad_recibida, cantidad_rechazada=0, ubicacion,
                  inspeccion=None, fecha_caducidad=None, origen_geografico="", observaciones="", fecha=None):
    """
    Recepción física: evalúa la inspección (PC-1 si es tubérculo), crea el lote MP en cuarentena,
    registra la entrada valorada al costo de la OC y genera el asiento de compra.
    """
    from ..permissions import exigir, puede_editar_estacion
    from .inventario import actualizar_costo_promedio, registrar_movimiento

    exigir(user, Modulo.INVENTARIOS, Nivel.CREAR, "Recepción de compra")
    if not puede_editar_estacion(user, Estacion.RECEPCION):
        raise ValidationError("Solo Recepción, Compras o el administrador registran recepciones.")
    oc = OrdenCompra.objects.select_for_update().get(pk=linea.orden_id)
    if oc.estado not in (OrdenCompra.Estado.APROBADA, OrdenCompra.Estado.PARCIAL):
        raise ValidationError(f"La OC {oc.codigo} no está aprobada (estado: {oc.get_estado_display()}).")
    recibida = Decimal(str(cantidad_recibida))
    rechazada = Decimal(str(cantidad_rechazada or 0))
    aceptada = recibida - rechazada
    if recibida <= 0 or rechazada < 0 or aceptada < 0:
        raise ValidationError("Cantidades de recepción inválidas.")
    linea.refresh_from_db()
    if aceptada > linea.pendiente * Decimal("1.05"):
        raise ValidationError(f"Se aceptan {aceptada} pero solo quedan {linea.pendiente} pendientes (tolerancia 5 %).")

    inspeccion = inspeccion or {}
    control = "PC-1" if linea.producto.codigo.startswith("MP-TUB") else None
    desviaciones = evaluar_especificacion(control, inspeccion) if control else []
    prov = oc.proveedor
    lote = None
    if aceptada > 0:
        vida = linea.producto.vida_util_dias
        lote = Lote.objects.create(
            codigo=siguiente_codigo(Lote, f"MP-{linea.producto.codigo.split('-')[1]}"),
            producto=linea.producto, tipo=Lote.Tipo.MATERIA_PRIMA, cantidad_inicial=aceptada,
            unidad=linea.producto.unidad_medida, proveedor=prov.nombre, proveedor_ref=prov,
            origen_geografico=origen_geografico or prov.ciudad,
            fecha_caducidad=fecha_caducidad or (timezone.localdate() + timedelta(days=vida) if vida else None),
            estacion_responsable=Estacion.RECEPCION, creado_por=user, costo_unitario=linea.costo_unitario,
            estado=Lote.Estado.CUARENTENA if desviaciones else Lote.Estado.LIBERADO,
        )
    rec = RecepcionCompra.objects.create(
        codigo=siguiente_codigo(RecepcionCompra, "REC"), linea=linea, cantidad_recibida=recibida,
        cantidad_aceptada=aceptada, cantidad_rechazada=rechazada, lote=lote, ubicacion=ubicacion,
        inspeccion=inspeccion, conforme=not desviaciones, desviaciones=desviaciones, recibido_por=user,
        observaciones=observaciones, **({"fecha": fecha} if fecha else {}))
    if lote:
        registrar_movimiento(user=user, tipo="ENTRADA", lote=lote, cantidad=aceptada, ubicacion_destino=ubicacion,
                             recepcion=rec, referencia=oc.codigo, estacion=Estacion.RECEPCION,
                             costo_unitario=linea.costo_unitario, fecha=fecha)
        actualizar_costo_promedio(linea.producto, aceptada, linea.costo_unitario)
    DetalleOrdenCompra.objects.filter(pk=linea.pk).update(cantidad_recibida=linea.cantidad_recibida + aceptada)
    pendientes = [d.pendiente for d in oc.detalles.all()]
    oc.estado = OrdenCompra.Estado.RECIBIDA if all(p <= 0 for p in pendientes) else OrdenCompra.Estado.PARCIAL
    if oc.estado == OrdenCompra.Estado.RECIBIDA:
        oc.fecha_cierre = timezone.localtime(rec.fecha).date()
    oc.save(update_fields=["estado", "fecha_cierre"])
    auditar(user, "CREAR", rec, detalle=f"Recepción {rec.codigo}: {aceptada} aceptado, {rechazada} rechazado"
            + (f" · desviaciones: {'; '.join(desviaciones)}" if desviaciones else ""), modulo=Modulo.ABASTECIMIENTO)
    return rec


def necesidades_de_compra(horizonte_dias=30):
    """
    Requerimiento de insumos = receta × producción pendiente de órdenes planificadas/en proceso
    + reposición hasta el mínimo/punto de reorden. Se descuenta el stock disponible y lo que ya está
    pedido en OC abiertas. Solo devuelve líneas con cantidad a comprar > 0.
    """
    from .analitica import punto_reorden
    req = defaultdict(lambda: CERO)
    motivo = defaultdict(list)
    hasta = timezone.localdate() + timedelta(days=horizonte_dias)
    for op in OrdenProduccion.objects.filter(estado__in=["PLAN", "PROC"], fecha_planificada__lte=hasta):
        for r in op.requerimientos():
            if r["cantidad"] > 0:
                req[r["insumo"].pk] += r["cantidad"]
                motivo[r["insumo"].pk].append(f"{op.codigo}: {r['cantidad']}")
    filas = []
    tipos = [Categoria.Tipo.MATERIA_PRIMA, Categoria.Tipo.INSUMO, Categoria.Tipo.EMPAQUE]
    for p in Producto.objects.filter(activo=True, categoria__tipo__in=tipos).select_related("categoria"):
        stock = p.stock_total()
        en_camino = sum((d.pendiente for d in DetalleOrdenCompra.objects.filter(
            producto=p, orden__estado__in=["BORRADOR", "APROBADA", "PARCIAL"])), CERO)
        pr = punto_reorden(p)
        objetivo = max(p.stock_minimo or CERO, pr["valor"] if pr["disponible"] else CERO)
        necesario = req.get(p.pk, CERO) + objetivo
        comprar = necesario - stock - en_camino
        if comprar > 0:
            filas.append({
                "producto": p, "requerido_produccion": req.get(p.pk, CERO), "objetivo_stock": objetivo,
                "stock": stock, "en_camino": en_camino, "comprar": comprar.quantize(Decimal("0.001")),
                "motivos": motivo.get(p.pk, []) + ([f"Reponer hasta {objetivo}"] if objetivo else []),
                "proveedores": list(p.proveedores.filter(activo=True)),
            })
    return filas
