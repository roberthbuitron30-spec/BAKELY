"""
Módulo 5 · Gestión de clientes, pedidos y ventas

Pedido (tienda o ERP) → reserva de stock FEFO → despacho (Módulo 4) → factura/venta → reclamos y
devoluciones. Las devoluciones físicas reingresan por Kardex y generan nota de crédito contable.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from ..models import (
    Canal, Cliente, DetallePedido, Lote, Modulo, MovimientoKardex, Nivel, Pedido, Reclamo, Reserva, UbicacionWMS,
    Venta, Zona,
)
from .auditoria import auditar, crear_con_codigo, siguiente_codigo, atomico

CERO = Decimal("0")
C = Decimal("0.01")


def cliente_desde_tienda(*, nombre, email, telefono="", direccion="", usuario=None):
    """La tienda en línea crea (o reutiliza por correo) un cliente de tipo consumidor final."""
    cli = Cliente.objects.filter(email__iexact=email).first() if email else None
    if cli:
        return cli
    return crear_con_codigo(Cliente, "CLI", nombre=nombre, email=email, telefono=telefono, direccion=direccion,
                            tipo=Cliente.Tipo.FINAL, canal=Canal.TIENDA_WEB,
                            usuario=usuario if usuario and not hasattr(usuario, "cliente_erp") else None)


@atomico
def crear_pedido(user, *, cliente: Cliente, lineas, canal=None, destino=None, fecha_requerida=None, prioridad=2,
                 direccion="", declara_mayor_edad=False, desde_tienda=False):
    """lineas: [(producto, cantidad)] al precio de lista vigente."""
    if not desde_tienda:
        from ..permissions import exigir
        exigir(user, Modulo.VENTAS, Nivel.CREAR, "Crear pedido")
    if not lineas:
        raise ValidationError("El pedido no tiene productos.")
    if any(p.requiere_mayoria_edad for p, _ in lineas) and desde_tienda and not declara_mayor_edad:
        raise ValidationError("La venta de bebidas alcohólicas es solo para mayores de 18 años.")
    autenticado = user is not None and user.is_authenticated
    pedido = crear_con_codigo(
        Pedido, "PED", cliente=cliente, nombre=cliente.nombre, email=cliente.email or "sin-correo@upec.edu.ec",
        telefono=cliente.telefono, direccion=direccion or cliente.direccion, canal=canal or cliente.canal,
        destino=destino, fecha_requerida=fecha_requerida, prioridad=prioridad, declara_mayor_edad=declara_mayor_edad,
        usuario_web=user if (desde_tienda and autenticado) else None,
        vendedor=user if (autenticado and not desde_tienda) else None, estado=Pedido.Estado.CONFIRMADO)
    for producto, cantidad in lineas:
        DetallePedido.objects.create(pedido=pedido, producto=producto, cantidad=int(cantidad),
                                     precio_unitario=producto.precio_venta)
    pedido.recalcular_total()
    pedido.save(update_fields=["total"])
    if autenticado:
        auditar(user, "CREAR", pedido, detalle=f"Pedido {pedido.codigo} ({pedido.get_canal_display()})",
                modulo=Modulo.VENTAS)
    return pedido


@atomico
def reservar_pedido(user, pedido: Pedido):
    """Compromete stock liberado (FEFO) para cada línea. Falla sin reservar nada si falta stock."""
    from ..permissions import exigir
    from .inventario import sugerir_picking
    exigir(user, Modulo.VENTAS, Nivel.MODIFICAR, "Reservar pedido")
    if pedido.estado not in (Pedido.Estado.CONFIRMADO, Pedido.Estado.PAGADO):
        raise ValidationError(f"El pedido está {pedido.get_estado_display()}; no se puede reservar.")
    faltantes, plan_total = [], []
    for d in pedido.detalles.select_related("producto"):
        ya = sum((r.cantidad for r in d.reservas.filter(activa=True)), CERO)
        plan, falta = sugerir_picking(d.producto, d.pendiente - ya)
        if falta > 0:
            faltantes.append(f"{d.producto.nombre}: faltan {falta} {d.producto.unidad_medida}")
        plan_total.append((d, plan))
    if faltantes:
        raise ValidationError("Stock disponible insuficiente. " + "; ".join(faltantes))
    for d, plan in plan_total:
        for x in plan:
            Reserva.objects.create(detalle_pedido=d, lote=x["lote"], ubicacion=x["ubicacion"], cantidad=x["cantidad"],
                                   creada_por=user)
    pedido.estado = Pedido.Estado.RESERVADO
    pedido.save(update_fields=["estado"])
    auditar(user, "EDITAR", pedido, cambios={"estado": ["CONF", "RESERV"]}, modulo=Modulo.VENTAS)
    return pedido


@atomico
def cancelar_pedido(user, pedido: Pedido, motivo=""):
    from ..permissions import exigir
    exigir(user, Modulo.VENTAS, Nivel.MODIFICAR, "Cancelar pedido")
    if pedido.estado in (Pedido.Estado.DESPACHADO, Pedido.Estado.ENTREGADO):
        raise ValidationError("El pedido ya salió de planta; registre una devolución.")
    Reserva.objects.filter(detalle_pedido__pedido=pedido, activa=True).update(activa=False)
    antes = pedido.estado
    pedido.estado = Pedido.Estado.CANCELADO
    pedido.save(update_fields=["estado"])
    auditar(user, "EDITAR", pedido, cambios={"estado": [antes, "CANCEL"]}, detalle=motivo, modulo=Modulo.VENTAS)


def _q(v):
    return Decimal(v).quantize(C, rounding=ROUND_HALF_UP)


@atomico
def facturar_pedido(user, pedido: Pedido, fecha=None):
    """Emite la venta (subtotal + IVA por tarifa del producto) y su asiento contable."""
    from ..permissions import exigir
    from .contabilidad import contabilizar_venta
    exigir(user, Modulo.VENTAS, Nivel.AUTORIZAR, "Facturar pedido")
    if hasattr(pedido, "venta"):
        raise ValidationError(f"El pedido ya tiene la venta {pedido.venta.numero}.")
    if pedido.estado == Pedido.Estado.CANCELADO:
        raise ValidationError("No se factura un pedido cancelado.")
    if not pedido.cliente:
        raise ValidationError("Asigne un cliente al pedido antes de facturar.")
    subtotal = iva = CERO
    for d in pedido.detalles.select_related("producto"):
        subtotal += _q(d.subtotal)
        iva += _q(d.subtotal * d.producto.tarifa_iva_pct / 100)
    venta = Venta.objects.create(numero=siguiente_codigo(Venta, "FAC", campo="numero", ancho=6), pedido=pedido,
                                 cliente=pedido.cliente, canal=pedido.canal, subtotal=subtotal, iva=iva,
                                 total=subtotal + iva, emitida_por=user, **({"fecha": fecha} if fecha else {}))
    contabilizar_venta(venta, user)
    auditar(user, "CREAR", venta, detalle=f"Venta {venta.numero} total {venta.total}", modulo=Modulo.VENTAS)
    return venta


@atomico
def registrar_reclamo(user, *, tipo, descripcion, cliente=None, pedido=None, lote=None, unidad=None,
                      cantidad_devuelta=0):
    from ..permissions import exigir
    exigir(user, Modulo.VENTAS, Nivel.CREAR, "Registrar reclamo")
    if unidad and not lote:
        lote = unidad.lote
    if pedido and not cliente:
        cliente = pedido.cliente
    r = crear_con_codigo(Reclamo, "RCL", tipo=tipo, descripcion=descripcion, cliente=cliente, pedido=pedido, lote=lote,
                         unidad=unidad, cantidad_devuelta=cantidad_devuelta, registrado_por=user)
    auditar(user, "CREAR", r, modulo=Modulo.VENTAS)
    return r


@atomico
def procesar_devolucion(user, reclamo: Reclamo, *, ubicacion=None, nota_credito=True, resolucion="", fecha=None):
    """
    Reingresa la cantidad devuelta a ZONA-MER (cuarentena física), deja el lote retenido si el reclamo
    es de calidad, y emite la nota de crédito contable si hubo venta.
    """
    from ..permissions import exigir
    from .contabilidad import contabilizar_devolucion_monetaria
    from .inventario import registrar_movimiento
    exigir(user, Modulo.VENTAS, Nivel.AUTORIZAR, "Procesar devolución")
    if not reclamo.lote or reclamo.cantidad_devuelta <= 0:
        raise ValidationError("La devolución necesita lote y cantidad devuelta.")
    if reclamo.movimientos.exists():
        raise ValidationError("Esta devolución ya fue procesada.")
    ubicacion = ubicacion or UbicacionWMS.objects.filter(zona=Zona.MER).first()
    mov = registrar_movimiento(user=user, tipo=MovimientoKardex.Tipo.DEVOLUCION, lote=reclamo.lote,
                               cantidad=reclamo.cantidad_devuelta, ubicacion_destino=ubicacion, reclamo=reclamo,
                               pedido=reclamo.pedido, referencia=reclamo.codigo, omitir_permiso_modulo=True,
                               estacion="ALMACEN", verificar_estacion=False, fecha=fecha)
    if nota_credito and reclamo.pedido_id and hasattr(reclamo.pedido, "venta"):
        linea = reclamo.pedido.detalles.filter(producto=reclamo.lote.producto).first()
        if linea:
            base = _q(linea.precio_unitario * reclamo.cantidad_devuelta)
            contabilizar_devolucion_monetaria(reclamo, base, _q(base * linea.producto.tarifa_iva_pct / 100), user, fecha=fecha)
    if reclamo.tipo in (Reclamo.Tipo.RECLAMO, Reclamo.Tipo.RETIRO) and reclamo.lote.estado == Lote.Estado.LIBERADO:
        Lote.objects.filter(pk=reclamo.lote_id).update(estado=Lote.Estado.RETENIDO)
    reclamo.estado, reclamo.resolucion, reclamo.fecha_cierre = Reclamo.Estado.RESUELTO, resolucion, fecha or timezone.now()
    reclamo.save(update_fields=["estado", "resolucion", "fecha_cierre"])
    return mov


def historial_cliente(cliente: Cliente):
    pedidos = cliente.pedidos.prefetch_related("detalles__producto").order_by("-creado")
    return {
        "pedidos": pedidos,
        "pendientes": pedidos.exclude(estado__in=["ENTREG", "CANCEL"]),
        "ventas": cliente.ventas.order_by("-fecha"),
        "reclamos": cliente.reclamos.order_by("-fecha"),
        "total_comprado": sum((v.total for v in cliente.ventas.filter(estado="EMITIDA")), CERO),
    }
