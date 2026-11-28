"""
Módulo 4 · Distribución y planificación de rutas

Pedidos reservados → despacho (cliente o CEDI) → picking → confirmación de salida (Kardex, costo de
ventas o traslado al CEDI, contrato JSON) → entrega (resultado, costo logístico, distancia).

Rutas: el orden de paradas lo propone `organizar_entregas` con reglas explícitas (prioridad, ciudad,
fecha requerida). No hay optimización matemática, GPS ni cálculo de distancias por mapa: las
distancias y costos se registran a mano. Quedan como extensiones (ver README).
"""
import json
import logging
import urllib.request
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from ..models import (
    DetalleDespacho, DetallePedido, Despacho, Destino, EmpaqueLogistico, Lote, Modulo, MovimientoKardex, Nivel, Pedido,
    Reserva, Ruta, UnidadSerializada,
)
from .auditoria import auditar, crear_con_codigo, atomico

log = logging.getLogger("bakely")
CERO = Decimal("0")
CONTRATO_VERSION = "2.0.0"


@atomico
def crear_despacho(user, *, destino: Destino, fecha_programada, pedidos=(), lineas=(), vehiculo=None, prioridad=2,
                   responsable=None, transportista="", conductor="", guia_remision="", observaciones=""):
    """
    `pedidos`: pedidos RESERVADOS; cada reserva se vuelve una línea de picking.
    `lineas`: [(lote, ubicacion, cantidad)] para traslados al CEDI sin pedido.
    """
    from ..permissions import exigir
    exigir(user, Modulo.DISTRIBUCION, Nivel.CREAR, "Crear despacho")
    if not pedidos and not lineas:
        raise ValidationError("El despacho necesita pedidos reservados o líneas de traslado.")
    for p in pedidos:
        if p.estado != Pedido.Estado.RESERVADO:
            raise ValidationError(f"El pedido {p.codigo} no tiene stock reservado.")
        if p.despachos.exclude(estado__in=["NOENTREGA", "ERROR"]).exists():
            raise ValidationError(f"El pedido {p.codigo} ya está en otro despacho.")
    d = crear_con_codigo(
        Despacho, "DSP", destino=destino, cedi_destino=destino.codigo if destino.tipo == Destino.Tipo.CEDI else "",
        fecha_programada=fecha_programada, vehiculo=vehiculo, placa_vehiculo=vehiculo.placa if vehiculo else "",
        transportista=transportista or (vehiculo.transportista if vehiculo else ""), conductor=conductor,
        guia_remision=guia_remision, prioridad=prioridad, responsable=responsable or user, creado_por=user,
        observaciones=observaciones)
    d.pedidos.set(pedidos)
    for p in pedidos:
        for r in Reserva.objects.filter(detalle_pedido__pedido=p, activa=True).select_related("lote__producto"):
            DetalleDespacho.objects.create(despacho=d, lote=r.lote, ubicacion_origen=r.ubicacion, cantidad=r.cantidad,
                                           unidades_empaque=int(r.cantidad) if r.lote.unidad in ("bot", "und") else 0,
                                           detalle_pedido=r.detalle_pedido)
    for lote, ubicacion, cantidad in lineas:
        DetalleDespacho.objects.create(despacho=d, lote=lote, ubicacion_origen=ubicacion, cantidad=cantidad,
                                       unidades_empaque=int(cantidad) if lote.unidad in ("bot", "und") else 0)
    auditar(user, "CREAR", d, detalle=f"Despacho a {destino}", modulo=Modulo.DISTRIBUCION)
    return d


def construir_contrato_cedi(despacho: Despacho) -> dict:
    """Contrato estándar `despacho_planta_hacia_cedi` (v2 añade pedidos, ITF-14 y cajas)."""
    cfg = settings.BAKELY
    items = []
    for det in despacho.detalles.select_related("lote__producto", "ubicacion_origen", "detalle_pedido__pedido"):
        lote, prod = det.lote, det.lote.producto
        calidad = {"estado_lote": lote.estado, "certificado_inocuidad": lote.certificado_inocuidad or None}
        if prod.linea == "BEBIDA":
            calidad.update({
                "graduacion_alcoholica_abv": float(lote.abv_final or prod.graduacion_abv or 0),
                "pcc1_conforme": lote.pcc1_conforme,
                "seriales": list(lote.unidades.filter(estado__in=["BODEGA", "DESPACHO"])
                                 .values_list("serial", flat=True)[: det.unidades_empaque or 0]),
            })
        else:
            calidad.update({
                "humedad_pct": float(lote.humedad_final_pct) if lote.humedad_final_pct is not None else None,
                "cenizas_pct": float(lote.cenizas_pct) if lote.cenizas_pct is not None else None,
            })
        cajas = despacho.empaques.filter(lote=lote).select_related("presentacion")
        items.append({
            "sku": prod.codigo, "descripcion": prod.nombre, "linea": prod.linea, "gtin13": prod.gtin13,
            "lote": lote.codigo, "cantidad": float(det.cantidad), "unidad": lote.unidad,
            "unidades_empaque": det.unidades_empaque,
            "contenido_neto_por_unidad": float(prod.contenido_neto) if prod.contenido_neto else None,
            "codigo_palet": det.codigo_palet or None,
            "pedido": det.detalle_pedido.pedido.codigo if det.detalle_pedido_id else None,
            "cajas": [{"codigo": c.codigo, "itf14": c.itf14, "unidades": c.unidades} for c in cajas],
            "fecha_elaboracion": lote.fecha_elaboracion.isoformat(),
            "fecha_caducidad": lote.fecha_caducidad.isoformat() if lote.fecha_caducidad else None,
            "regla_rotacion": prod.regla_rotacion, "ubicacion_origen": det.ubicacion_origen.codigo,
            "calidad": calidad, "trazabilidad_url": f"/trazabilidad/{lote.qr_token}/",
        })
    destino = despacho.destino
    return {
        "tipo_mensaje": "despacho_planta_hacia_cedi", "version_contrato": CONTRATO_VERSION,
        "emitido_en": timezone.now().isoformat(),
        "origen": {"planta_codigo": cfg["PLANTA_CODIGO"], "planta_nombre": cfg["PLANTA_NOMBRE"],
                   "institucion": cfg["INSTITUCION"]},
        "destino": {"cedi_codigo": despacho.cedi_destino or (destino.codigo if destino else None),
                    "nombre": destino.nombre if destino else None, "tipo": destino.tipo if destino else "CEDI"},
        "despacho": {
            "codigo": despacho.codigo, "fecha_programada": despacho.fecha_programada.isoformat(),
            "guia_remision": despacho.guia_remision or None,
            "pedidos": list(despacho.pedidos.values_list("codigo", flat=True)),
            "transporte": {"transportista": despacho.transportista, "placa": despacho.placa_vehiculo,
                           "conductor": despacho.conductor, "condicion_temperatura": despacho.temperatura_transporte},
        },
        "totales": {
            "lineas": len(items),
            "kg_almidon": sum(i["cantidad"] for i in items if i["linea"] == "ALMIDON" and i["unidad"] == "kg"),
            "botellas": sum(i["unidades_empaque"] for i in items if i["linea"] == "BEBIDA"),
            "cajas": sum(len(i["cajas"]) for i in items),
        },
        "items": items,
    }


def enviar_json(url, payload, token=None, timeout=15):
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8") or "{}"
        return {"status": resp.status, "body": json.loads(body) if body.strip().startswith("{") else body}


@atomico
def confirmar_despacho(user, despacho: Despacho, enviar_api=True, fecha=None):
    """Salida de planta: libera reservas, descarga Kardex, actualiza pedidos/unidades/cajas y contabiliza."""
    from ..permissions import exigir, puede_editar_estacion
    from .inventario import registrar_movimiento
    exigir(user, Modulo.DISTRIBUCION, Nivel.MODIFICAR, "Confirmar despacho")
    if not puede_editar_estacion(user, despacho.estacion_responsable):
        raise ValidationError("Solo Almacén/Despacho, Logística o el administrador confirman despachos.")
    if despacho.estado not in (Despacho.Estado.PREPARACION, Despacho.Estado.LISTO, Despacho.Estado.ERROR):
        raise ValidationError("El despacho ya salió de planta.")
    if despacho.estado != Despacho.Estado.ERROR:
        pendientes = despacho.detalles.filter(pickeado=False).count()
        if pendientes:
            raise ValidationError(f"Faltan {pendientes} líneas por pickear.")
        for det in despacho.detalles.select_related("lote", "ubicacion_origen", "detalle_pedido__pedido"):
            if det.lote.estado != Lote.Estado.LIBERADO:
                raise ValidationError(f"El lote {det.lote} no está liberado.")
            pedido = det.detalle_pedido.pedido if det.detalle_pedido_id else None
            if det.detalle_pedido_id:
                Reserva.objects.filter(detalle_pedido=det.detalle_pedido, lote=det.lote, ubicacion=det.ubicacion_origen,
                                       activa=True).update(activa=False)
            registrar_movimiento(user=user, tipo=MovimientoKardex.Tipo.SALIDA, lote=det.lote, cantidad=det.cantidad,
                                 ubicacion_origen=det.ubicacion_origen, despacho=despacho, pedido=pedido,
                                 referencia=despacho.codigo, estacion="ALMACEN", fecha=fecha)
            if det.detalle_pedido_id:
                DetallePedido.objects.filter(pk=det.detalle_pedido_id).update(
                    cantidad_despachada=det.detalle_pedido.cantidad_despachada + det.cantidad)
            seriales = det.lote.unidades.filter(estado="BODEGA").order_by("serial")[: det.unidades_empaque]
            UnidadSerializada.objects.filter(pk__in=[u.pk for u in seriales]).update(estado="DESPACHO")
        despacho.pedidos.update(estado=Pedido.Estado.DESPACHADO)
        despacho.empaques.update(estado=EmpaqueLogistico.Estado.DESPACHADO)
        despacho.fecha_envio = fecha or timezone.now()

    payload = construir_contrato_cedi(despacho)
    despacho.payload_enviado = payload
    despacho.estado = Despacho.Estado.ENVIADO
    if despacho.es_a_cedi and enviar_api and settings.BAKELY.get("CEDI_API_URL"):
        try:
            despacho.respuesta_cedi = enviar_json(settings.BAKELY["CEDI_API_URL"], payload,
                                                  settings.BAKELY.get("CEDI_API_TOKEN"))
        except Exception as exc:  # la mercadería ya salió: queda marcado para reintento
            log.exception("Error enviando contrato al CEDI")
            despacho.estado = Despacho.Estado.ERROR
            despacho.respuesta_cedi = {"error": str(exc)}
    despacho.save()
    auditar(user, "API" if despacho.es_a_cedi else "EDITAR", despacho,
            detalle=f"Salida confirmada → {despacho.get_estado_display()}", modulo=Modulo.DISTRIBUCION)
    return despacho


@atomico
def registrar_entrega(user, despacho: Despacho, *, resultado, fecha=None, recibido_por="", costo_logistico=None,
                      distancia_km=None, observaciones=""):
    from ..permissions import exigir
    from .contabilidad import contabilizar_costo_logistico
    exigir(user, Modulo.DISTRIBUCION, Nivel.MODIFICAR, "Registrar entrega")
    if despacho.estado not in (Despacho.Estado.ENVIADO, Despacho.Estado.CONFIRMADO):
        raise ValidationError("Solo se registra la entrega de un despacho que ya salió de planta.")
    R = Despacho.Resultado
    despacho.resultado_entrega = resultado
    despacho.fecha_entrega_real = fecha or timezone.now()
    despacho.recibido_por = recibido_por
    if costo_logistico is not None:
        despacho.costo_logistico = costo_logistico
    if distancia_km is not None:
        despacho.distancia_km = distancia_km
    if observaciones:
        despacho.observaciones = (despacho.observaciones + "\n" + observaciones).strip()
    if resultado in (R.COMPLETO, R.PARCIAL):
        despacho.estado = Despacho.Estado.CONFIRMADO if despacho.es_a_cedi else Despacho.Estado.ENTREGADO
        despacho.pedidos.update(estado=Pedido.Estado.ENTREGADO, fecha_entrega=despacho.fecha_entrega_real)
        despacho.empaques.update(estado=EmpaqueLogistico.Estado.ENTREGADO)
    else:
        despacho.estado = Despacho.Estado.NO_ENTREGADO
    despacho.save()
    contabilizar_costo_logistico(despacho, user)
    auditar(user, "EDITAR", despacho, detalle=f"Entrega: {despacho.get_resultado_entrega_display()}",
            modulo=Modulo.DISTRIBUCION)
    return despacho


def organizar_entregas(despachos):
    """
    Orden sugerido por reglas (no optimización): prioridad (1 primero) → ciudad del destino →
    fecha requerida más próxima → código. Devuelve la lista ordenada con el motivo.
    """
    def clave(d):
        fechas = [p.fecha_requerida for p in d.pedidos.all() if p.fecha_requerida]
        return (d.prioridad, (d.destino.ciudad if d.destino else "").lower(),
                min(fechas).isoformat() if fechas else "9999", d.codigo)
    return sorted(despachos, key=clave)


@atomico
def crear_ruta(user, *, despachos, vehiculo=None, fecha=None, km_inicio=None):
    from ..permissions import exigir
    exigir(user, Modulo.DISTRIBUCION, Nivel.CREAR, "Crear ruta")
    if not despachos:
        raise ValidationError("Seleccione al menos un despacho.")
    ruta = crear_con_codigo(Ruta, "RUT", vehiculo=vehiculo, fecha=fecha or timezone.localdate(), responsable=user,
                            km_inicio=km_inicio)
    for i, d in enumerate(organizar_entregas(despachos), start=1):
        Despacho.objects.filter(pk=d.pk).update(ruta=ruta, orden_en_ruta=i, vehiculo=vehiculo or d.vehiculo,
                                                placa_vehiculo=(vehiculo.placa if vehiculo else d.placa_vehiculo))
    auditar(user, "CREAR", ruta, detalle=f"{len(despachos)} paradas", modulo=Modulo.DISTRIBUCION)
    return ruta


@atomico
def cerrar_ruta(user, ruta: Ruta, km_fin=None):
    from ..permissions import exigir
    exigir(user, Modulo.DISTRIBUCION, Nivel.MODIFICAR, "Cerrar ruta")
    if km_fin is not None:
        ruta.km_fin = km_fin
    ruta.estado = Ruta.Estado.CERRADA
    ruta.full_clean()
    ruta.save()
    return ruta
