"""
Módulo 3 · Gestión de inventarios

`registrar_movimiento` es el único punto de escritura de existencias. Garantiza:
  · documento de origen según el tipo (no hay movimientos «huérfanos»),
  · cantidades positivas y sin saldos negativos (SELECT … FOR UPDATE),
  · permiso de módulo + regla de estación,
  · costo del movimiento (costo del lote) y asiento contable automático.
"""
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, Sum

from ..models import (
    ConteoCiclico, Existencia, Lote, Modulo, MovimientoKardex, Nivel, Producto, Reserva, UbicacionWMS, Zona,
)
from .auditoria import auditar, atomico

CERO = Decimal("0")
T = MovimientoKardex.Tipo


def _validar_origen(tipo, *, recepcion, orden, despacho, pedido, conteo, reclamo, autorizado_por, motivo_merma,
                    referencia, ubicacion_origen, ubicacion_destino):
    if tipo == T.ENTRADA and not recepcion:
        raise ValidationError("Una entrada debe provenir de una recepción de compra (Abastecimiento).")
    if tipo in (T.PRODUCCION, T.CONSUMO) and not orden:
        raise ValidationError("Producción y consumo requieren la orden de producción de origen.")
    if tipo == T.SALIDA and not (despacho or pedido):
        raise ValidationError("Una salida requiere el despacho o el pedido que la origina.")
    if tipo == T.MERMA and not motivo_merma:
        raise ValidationError("Indique el motivo de la merma.")
    if tipo == T.AJUSTE and not (conteo or (autorizado_por and referencia)):
        raise ValidationError("Un ajuste requiere un conteo físico o una autorización con referencia.")
    if tipo == T.DEVOLUCION and not reclamo:
        raise ValidationError("Una devolución requiere el reclamo que la registra.")
    if tipo in (T.ENTRADA, T.PRODUCCION, T.DEVOLUCION) and not ubicacion_destino:
        raise ValidationError("Las entradas requieren ubicación destino.")
    if tipo in (T.CONSUMO, T.SALIDA, T.MERMA) and not ubicacion_origen:
        raise ValidationError("Las salidas requieren ubicación origen.")
    if tipo == T.TRANSFERENCIA and not (ubicacion_origen and ubicacion_destino):
        raise ValidationError("La transferencia requiere origen y destino.")
    if tipo == T.TRANSFERENCIA and ubicacion_origen == ubicacion_destino:
        raise ValidationError("Origen y destino son la misma ubicación.")
    if tipo == T.AJUSTE and bool(ubicacion_origen) == bool(ubicacion_destino):
        raise ValidationError("Un ajuste lleva origen (faltante) o destino (sobrante), no ambos.")


@atomico
def registrar_movimiento(*, user, tipo, lote, cantidad, ubicacion_origen=None, ubicacion_destino=None, orden=None,
                         despacho=None, pedido=None, recepcion=None, conteo=None, reclamo=None, autorizado_por=None,
                         motivo_merma="", referencia="", estacion=None, costo_unitario=None, contabilizar=True,
                         omitir_permiso_modulo=False, verificar_estacion=True, fecha=None):
    from ..permissions import exigir, estacion_de, puede_editar_estacion

    cantidad = Decimal(str(cantidad))
    if cantidad <= 0:
        raise ValidationError("La cantidad debe ser positiva.")
    if not omitir_permiso_modulo:
        exigir(user, Modulo.INVENTARIOS, Nivel.CREAR, f"Movimiento {tipo}")
    _validar_origen(tipo, recepcion=recepcion, orden=orden, despacho=despacho, pedido=pedido, conteo=conteo,
                    reclamo=reclamo, autorizado_por=autorizado_por, motivo_merma=motivo_merma, referencia=referencia,
                    ubicacion_origen=ubicacion_origen, ubicacion_destino=ubicacion_destino)
    if tipo == T.AJUSTE and autorizado_por and not conteo:
        from ..permissions import puede
        if not puede(autorizado_por, Modulo.INVENTARIOS, Nivel.AUTORIZAR):
            raise PermissionDenied("El ajuste sin conteo debe autorizarlo alguien con nivel Autorizar en Inventarios.")

    # En órdenes de producción la operación ocurre en la estación del operario; en movimientos de bodega
    # (transferencia, merma, ajuste) manda la estación responsable de la ubicación.
    estacion = estacion or (estacion_de(user) if orden else None) or \
        (ubicacion_origen or ubicacion_destino).estacion_responsable
    if verificar_estacion and not puede_editar_estacion(user, estacion):
        auditar(user, "DENEGADO", lote, detalle=f"Movimiento {tipo} bloqueado", estacion_objeto=estacion,
                modulo=Modulo.INVENTARIOS)
        raise PermissionDenied("No puede registrar movimientos de otra estación.")

    lote = Lote.objects.select_for_update().get(pk=lote.pk)
    if ubicacion_origen:
        ex_o, _ = Existencia.objects.select_for_update().get_or_create(lote=lote, ubicacion=ubicacion_origen)
        # Stock comprometido con otros pedidos no se puede usar (el despacho libera sus reservas antes de salir).
        reservas = Reserva.objects.filter(lote=lote, ubicacion=ubicacion_origen, activa=True)
        if pedido:
            reservas = reservas.exclude(detalle_pedido__pedido=pedido)
        reservado = reservas.aggregate(s=Sum("cantidad"))["s"] or CERO
        if ex_o.cantidad - reservado < cantidad:
            raise ValidationError(f"Stock insuficiente en {ubicacion_origen}: disponible "
                                  f"{ex_o.cantidad - reservado} {lote.unidad}"
                                  + (f" ({reservado} reservado para pedidos)" if reservado else "") + ".")
        ex_o.cantidad = F("cantidad") - cantidad
        ex_o.save(update_fields=["cantidad", "actualizado"])
    if ubicacion_destino:
        if lote.estado == Lote.Estado.RECHAZADO and ubicacion_destino.zona != Zona.MER:
            raise ValidationError("Un lote rechazado solo puede moverse a ZONA-MER.")
        ex_d, _ = Existencia.objects.select_for_update().get_or_create(lote=lote, ubicacion=ubicacion_destino)
        ex_d.cantidad = F("cantidad") + cantidad
        ex_d.save(update_fields=["cantidad", "actualizado"])

    if costo_unitario is None:
        costo_unitario = lote.costo_unitario
    saldo = Existencia.objects.filter(lote=lote).aggregate(s=Sum("cantidad"))["s"] or CERO
    mov = MovimientoKardex.objects.create(
        tipo=tipo, lote=lote, cantidad=cantidad, unidad=lote.unidad, orden=orden, despacho=despacho, pedido=pedido,
        recepcion=recepcion, conteo=conteo, reclamo=reclamo, autorizado_por=autorizado_por,
        ubicacion_origen=ubicacion_origen, ubicacion_destino=ubicacion_destino, motivo_merma=motivo_merma,
        saldo_lote=saldo, referencia=referencia, usuario=user, estacion=estacion, costo_unitario=costo_unitario,
        **({"fecha": fecha} if fecha else {}))
    if saldo == 0 and tipo in (T.SALIDA, T.CONSUMO) and lote.estado == Lote.Estado.LIBERADO:
        Lote.objects.filter(pk=lote.pk).update(estado=Lote.Estado.AGOTADO)
    auditar(user, "CREAR", mov, detalle=f"Kardex {tipo} {cantidad} {lote.unidad}", modulo=Modulo.INVENTARIOS)
    if contabilizar:
        from .contabilidad import contabilizar_movimiento
        contabilizar_movimiento(mov)
    return mov


def actualizar_costo_promedio(producto: Producto, cantidad_entrante, costo_entrante):
    """Costo promedio ponderado del producto (informativo)."""
    stock_previo = producto.stock_total() - Decimal(str(cantidad_entrante))
    total = stock_previo + Decimal(str(cantidad_entrante))
    if total <= 0:
        return
    nuevo = (max(stock_previo, CERO) * producto.costo_promedio + Decimal(str(cantidad_entrante)) * costo_entrante) / total
    Producto.objects.filter(pk=producto.pk).update(costo_promedio=round(nuevo, 4))


def sugerir_picking(producto: Producto, cantidad, excluir_reservado=True):
    """Propone lotes/ubicaciones según FEFO (producto envasado) o FIFO (materia prima). Solo lotes liberados."""
    orden = ("lote__fecha_caducidad", "lote__fecha_elaboracion") if producto.regla_rotacion == "FEFO" \
        else ("lote__fecha_elaboracion", "lote__id")
    qs = (Existencia.objects.filter(lote__producto=producto, lote__estado=Lote.Estado.LIBERADO, cantidad__gt=0)
          .select_related("lote", "ubicacion").order_by(*orden))
    restante = Decimal(str(cantidad))
    plan = []
    for ex in qs:
        if restante <= 0:
            break
        libre = ex.cantidad
        if excluir_reservado:
            libre -= (Reserva.objects.filter(lote=ex.lote, ubicacion=ex.ubicacion, activa=True)
                      .aggregate(s=Sum("cantidad"))["s"] or CERO)
        if libre <= 0:
            continue
        tomar = min(libre, restante)
        plan.append({"lote": ex.lote, "ubicacion": ex.ubicacion, "cantidad": tomar, "caduca": ex.lote.fecha_caducidad})
        restante -= tomar
    return plan, max(restante, CERO)


@atomico
def registrar_conteo(user, *, lote, ubicacion, cantidad_fisica, fecha=None):
    """Conteo físico. No ajusta: deja la diferencia visible para que se autorice el ajuste."""
    from ..permissions import exigir
    exigir(user, Modulo.INVENTARIOS, Nivel.CREAR, "Registrar conteo")
    ex = Existencia.objects.filter(lote=lote, ubicacion=ubicacion).first()
    conteo = ConteoCiclico.objects.create(lote=lote, ubicacion=ubicacion, usuario=user,
                                          cantidad_sistema=ex.cantidad if ex else CERO,
                                          cantidad_fisica=Decimal(str(cantidad_fisica)),
                                          **({"fecha": fecha} if fecha else {}))
    auditar(user, "CREAR", conteo, detalle=f"Conteo: sistema {conteo.cantidad_sistema} / físico {conteo.cantidad_fisica}",
            modulo=Modulo.INVENTARIOS)
    return conteo


@atomico
def ajustar_por_conteo(user, conteo: ConteoCiclico):
    """Lleva el sistema al conteo físico (requiere nivel Autorizar en Inventarios)."""
    from ..permissions import exigir
    exigir(user, Modulo.INVENTARIOS, Nivel.AUTORIZAR, "Ajuste por conteo")
    if conteo.ajustado:
        raise ValidationError("Este conteo ya fue ajustado.")
    dif = conteo.diferencia
    mov = None
    if dif:
        kwargs = {"ubicacion_destino": conteo.ubicacion} if dif > 0 else {"ubicacion_origen": conteo.ubicacion}
        mov = registrar_movimiento(user=user, tipo=T.AJUSTE, lote=conteo.lote, cantidad=abs(dif), conteo=conteo,
                                   autorizado_por=user, referencia=f"Conteo #{conteo.pk}", **kwargs)
    ConteoCiclico.objects.filter(pk=conteo.pk).update(ajustado=True)
    return mov


def alertas_stock():
    """Productos bajo mínimo o bajo punto de reorden (cuando existe el dato o se puede calcular)."""
    from .analitica import punto_reorden
    alertas = []
    for p in Producto.objects.filter(activo=True).select_related("categoria"):
        stock = p.stock_total()
        pr = punto_reorden(p)
        if p.stock_minimo and stock < p.stock_minimo:
            alertas.append({"producto": p, "stock": stock, "nivel": "MINIMO", "umbral": p.stock_minimo,
                            "texto": f"bajo el mínimo ({p.stock_minimo} {p.unidad_medida})"})
        elif pr["disponible"] and stock <= pr["valor"]:
            alertas.append({"producto": p, "stock": stock, "nivel": "REORDEN", "umbral": pr["valor"],
                            "texto": f"en punto de reorden ({pr['valor']} {p.unidad_medida})"})
    return alertas


def ubicacion_por_defecto(producto: Producto):
    zona = producto.zona_wms_default or Zona.ALM_SECOS
    return UbicacionWMS.objects.filter(zona=zona, activa=True).order_by("id").first()
