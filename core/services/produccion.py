"""
Módulo 2 · Producción y control del proceso

Consumos y salidas de producción pasan por Kardex (con costo); el eBR documenta etapas, PCC y
responsables; la liberación de lotes queda reservada al nivel Autorizar.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Sum
from django.utils import timezone

from ..models import (
    CorteDestilacion, Equipo, Estacion, LecturaIoT, Lote, Modulo, MovimientoKardex, Nivel, OrdenProduccion,
    RegistroEtapa, UnidadSerializada,
)
from .auditoria import auditar, crear_con_codigo, siguiente_codigo, atomico

CERO = Decimal("0")


@atomico
def crear_orden(user, *, producto, cantidad_planificada, fecha_planificada=None, equipo=None, responsable=None,
                observaciones=""):
    from ..permissions import exigir
    exigir(user, Modulo.PRODUCCION, Nivel.AUTORIZAR, "Crear orden de producción")
    prefijo = "OP-A" if producto.linea == "ALMIDON" else "OP-B"
    op = crear_con_codigo(OrdenProduccion, prefijo, linea=producto.linea, producto=producto,
                          cantidad_planificada=cantidad_planificada, unidad=producto.unidad_medida,
                          fecha_planificada=fecha_planificada or timezone.localdate(), equipo=equipo,
                          responsable=responsable, creada_por=user, observaciones=observaciones,
                          etapa_actual=Estacion.RECEPCION if producto.linea == "ALMIDON" else Estacion.FERMENTACION)
    auditar(user, "CREAR", op, modulo=Modulo.PRODUCCION)
    return op


@atomico
def consumir_insumo(user, orden: OrdenProduccion, *, lote: Lote, cantidad, ubicacion=None, fecha=None):
    """Descarga un insumo hacia la orden. Exige lote liberado (FIFO lo sugiere la pantalla)."""
    from .inventario import registrar_movimiento
    if lote.estado != Lote.Estado.LIBERADO:
        raise ValidationError(f"El lote {lote.codigo} está {lote.get_estado_display()}: no se puede consumir.")
    if orden.estado in (OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA):
        raise ValidationError("La orden está cerrada.")
    ubicacion = ubicacion or lote.existencias.filter(cantidad__gt=0).order_by("-cantidad").first().ubicacion
    mov = registrar_movimiento(user=user, tipo=MovimientoKardex.Tipo.CONSUMO, lote=lote, cantidad=cantidad,
                               ubicacion_origen=ubicacion, orden=orden, referencia=orden.codigo, fecha=fecha)
    lote_pt = orden.lotes.filter(tipo=Lote.Tipo.TERMINADO).first()
    if lote_pt:
        lote_pt.lotes_origen.add(lote)
    if orden.estado == OrdenProduccion.Estado.PLANIFICADA:
        OrdenProduccion.objects.filter(pk=orden.pk).update(estado="PROC", fecha_inicio=fecha or timezone.now())
    return mov


def _valor(qs):
    return sum(((m.cantidad * m.costo_unitario) for m in qs if m.costo_unitario is not None), CERO)


@atomico
def registrar_produccion(user, orden: OrdenProduccion, *, cantidad, ubicacion, lote=None, cerrar=False,
                         fecha_caducidad=None, crear_unidades=False, prefijo_serial=None, fecha=None, **campos_lote):
    """
    Ingresa producto terminado. Costeo: el costo acumulado en la orden (consumos − lo ya transferido)
    se asigna proporcionalmente a lo producido frente a lo pendiente; al cerrar se asigna todo el saldo.
    """
    from .inventario import registrar_movimiento
    cantidad = Decimal(str(cantidad))
    consumido = _valor(orden.movimientos.filter(tipo="CONSUMO"))
    transferido = _valor(orden.movimientos.filter(tipo="PRODUCCION"))
    disponible = max(consumido - transferido, CERO)
    pendiente = max(orden.cantidad_planificada - orden.cantidad_ejecutada, cantidad)
    asignado = disponible if cerrar else disponible * (cantidad / pendiente)
    costo_u = (asignado / cantidad).quantize(Decimal("0.0001")) if cantidad and consumido else None

    if lote is None:
        vida = orden.producto.vida_util_dias
        lote = Lote.objects.create(
            codigo=siguiente_codigo(Lote, f"PT-{orden.producto.codigo.split('-')[1]}"), producto=orden.producto,
            orden=orden, tipo=Lote.Tipo.TERMINADO, cantidad_inicial=cantidad, unidad=orden.producto.unidad_medida,
            fecha_caducidad=fecha_caducidad or (timezone.localdate() + timedelta(days=vida) if vida else None),
            estacion_responsable=Estacion.ENVASADO, creado_por=user, costo_unitario=costo_u, **campos_lote)
        origenes = Lote.objects.filter(movimientos__orden=orden, movimientos__tipo="CONSUMO").distinct()
        lote.lotes_origen.add(*origenes)
    elif costo_u is not None and lote.costo_unitario is None:
        Lote.objects.filter(pk=lote.pk).update(costo_unitario=costo_u)
        lote.refresh_from_db()
    mov = registrar_movimiento(user=user, tipo=MovimientoKardex.Tipo.PRODUCCION, lote=lote, cantidad=cantidad,
                               ubicacion_destino=ubicacion, orden=orden, referencia=orden.codigo,
                               costo_unitario=costo_u, fecha=fecha)
    if crear_unidades:
        base = prefijo_serial or lote.codigo
        existentes = lote.unidades.count()
        UnidadSerializada.objects.bulk_create([
            UnidadSerializada(lote=lote, serial=f"{base}-{existentes + i:05d}", ubicacion=ubicacion, envasado_por=user)
            for i in range(1, int(cantidad) + 1)])
    if cerrar:
        OrdenProduccion.objects.filter(pk=orden.pk).update(estado="CERRADA", fecha_cierre=fecha or timezone.now())
    return lote, mov


@atomico
def registrar_etapa(user, orden: OrdenProduccion, *, estacion, etapa, control="GEN", variables=None, equipo=None,
                    lote=None, cantidad_entrada=None, cantidad_salida=None, merma=None, observaciones="",
                    corte=None, origen_detalle="", fecha=None):
    """Firma una etapa del eBR; si es PCC-1 crea el corte. Consolida resultados de calidad en el lote."""
    from ..permissions import exigir, puede_editar_estacion
    exigir(user, Modulo.PRODUCCION, Nivel.CREAR, "Registrar etapa eBR")
    if not puede_editar_estacion(user, estacion):
        auditar(user, "DENEGADO", orden, detalle=f"Registro eBR en {estacion}", estacion_objeto=estacion,
                modulo=Modulo.PRODUCCION)
        raise PermissionDenied("Solo puede registrar etapas de su propia estación.")
    if control == "PCC-1" and not corte:
        raise ValidationError("PCC-1 exige el detalle de cortes de destilación.")
    variables = {k: (float(v) if isinstance(v, Decimal) else v) for k, v in (variables or {}).items()}
    reg = RegistroEtapa.objects.create(
        orden=orden, estacion=estacion, etapa=etapa, control=control, variables=variables, equipo=equipo,
        lote=lote, cantidad_entrada=cantidad_entrada, cantidad_salida=cantidad_salida, merma=merma,
        observaciones=observaciones, registrado_por=user, firmado=True, **({"fecha": fecha} if fecha else {}))
    if corte:
        c = CorteDestilacion.objects.create(registro=reg, **corte)
        reg.refresh_from_db()
        if reg.lote_id and c.conforme:
            Lote.objects.filter(pk=reg.lote_id).update(abv_final=c.abv_corazon)
    if reg.lote_id and reg.control == "PC-2" and "humedad_final_pct" in reg.variables:
        Lote.objects.filter(pk=reg.lote_id).update(humedad_final_pct=reg.variables["humedad_final_pct"])
    # Se lee el estado en la base (la instancia recibida puede estar desactualizada): una orden cerrada
    # no se reabre por registrar una etapa tardía.
    qs = OrdenProduccion.objects.filter(pk=orden.pk)
    qs.filter(estado=OrdenProduccion.Estado.PLANIFICADA).update(estado="PROC", fecha_inicio=fecha or timezone.now())
    qs.exclude(estado__in=["CERRADA", "ANULADA"]).update(etapa_actual=estacion)
    auditar(user, "CREAR", reg, detalle=f"eBR {reg.control} conforme={reg.conforme} {origen_detalle}".strip(),
            modulo=Modulo.PRODUCCION)
    return reg


@atomico
def liberar_lote(user, lote: Lote, forzar=False, motivo=""):
    from ..permissions import es_admin, puede
    if not (es_admin(user) or puede(user, Modulo.PRODUCCION, Nivel.AUTORIZAR)):
        auditar(user, "DENEGADO", lote, detalle="Intento de liberación sin nivel Autorizar", modulo=Modulo.PRODUCCION)
        raise PermissionDenied("Solo la Dirección de Planta puede liberar lotes.")
    ok, motivos = lote.puede_liberarse()
    if not ok and not forzar:
        raise ValidationError(motivos)
    antes = lote.estado
    lote.estado, lote.liberado_por, lote.fecha_liberacion = Lote.Estado.LIBERADO, user, timezone.now()
    lote.save(update_fields=["estado", "liberado_por", "fecha_liberacion"])
    auditar(user, "LIBERAR", lote, cambios={"estado": [antes, lote.estado]}, modulo=Modulo.PRODUCCION,
            detalle=("LIBERACIÓN FORZADA: " + motivo + " | " + "; ".join(motivos)) if not ok else "Conforme")
    return lote


@atomico
def retener_lote(user, lote: Lote, motivo, rechazar=False):
    from ..permissions import es_admin, puede
    if not (es_admin(user) or puede(user, Modulo.PRODUCCION, Nivel.AUTORIZAR)):
        raise PermissionDenied("Solo la Dirección de Planta puede retener o rechazar lotes.")
    antes = lote.estado
    lote.estado = Lote.Estado.RECHAZADO if rechazar else Lote.Estado.RETENIDO
    lote.save(update_fields=["estado"])
    lote.unidades.update(estado=UnidadSerializada.Estado.BLOQUEADA)
    auditar(user, "RECHAZAR", lote, cambios={"estado": [antes, lote.estado]}, detalle=motivo, modulo=Modulo.PRODUCCION)
    return lote


def registrar_lectura_manual(user, *, equipo: Equipo, variable, valor):
    """Lectura tomada por un operario (o dictada al asistente). Queda con origen MANUAL."""
    from ..permissions import exigir, puede_editar_estacion
    from .iot import procesar_lectura_iot
    exigir(user, Modulo.PRODUCCION, Nivel.CREAR, "Registrar lectura de proceso")
    if not puede_editar_estacion(user, equipo.estacion):
        auditar(user, "DENEGADO", equipo, detalle=f"Lectura manual en {equipo.codigo} bloqueada",
                estacion_objeto=equipo.estacion, modulo=Modulo.PRODUCCION)
        raise PermissionDenied(f"El equipo {equipo.codigo} pertenece a {equipo.get_estacion_display()}.")
    lectura = procesar_lectura_iot(dispositivo=f"manual:{user.username}", variable=variable, valor=valor,
                                   equipo_codigo=equipo.codigo, origen=LecturaIoT.Origen.MANUAL, usuario=user)
    auditar(user, "CREAR", lectura, detalle=f"Lectura manual {lectura.variable}={lectura.valor}",
            estacion_objeto=equipo.estacion, modulo=Modulo.PRODUCCION)
    return lectura


def plan_vs_ejecutado(desde=None, hasta=None):
    qs = OrdenProduccion.objects.exclude(estado="ANULADA").select_related("producto")
    if desde:
        qs = qs.filter(fecha_planificada__gte=desde)
    if hasta:
        qs = qs.filter(fecha_planificada__lte=hasta)
    filas = []
    for o in qs:
        ej = o.cantidad_ejecutada
        filas.append({"orden": o, "planificado": o.cantidad_planificada, "ejecutado": ej, "unidad": o.unidad,
                      "cumplimiento_pct": round(ej / o.cantidad_planificada * 100, 1) if o.cantidad_planificada else None})
    return filas
