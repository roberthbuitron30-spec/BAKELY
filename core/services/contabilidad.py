"""
Módulo 7 · Contabilidad

Asientos de partida doble generados por las operaciones (compras, consumos, producción, mermas,
ajustes, traslados al CEDI, ventas, devoluciones y costos logísticos) y reportes: libro diario,
mayor, balance de comprobación, estado de resultados y conciliación inventario ↔ contabilidad.

Valoración: costo específico por lote (Lote.costo_unitario). Un movimiento cuyo lote no tiene
costo no genera asiento y aparece en la conciliación como «sin costo».

El plan de cuentas es una base simplificada para la planta piloto; ajústelo con el área
financiera de la UPEC (y el catálogo que exija su normativa) antes de usarlo como libro oficial.
"""
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q, Sum

from .auditoria import atomico
from ..models import (
    AsientoContable, Categoria, CuentaContable, Existencia, LineaAsiento, Lote, MovimientoKardex, Proveedor,
)

CERO = Decimal("0")
C = Decimal("0.01")
# Cada movimiento se valora redondeado al centavo; la valoración física usa costo unitario con 4 decimales.
TOLERANCIA_REDONDEO = Decimal("0.10")

# código, nombre, tipo, padre, acepta_movimiento
PLAN_CUENTAS = [
    ("1", "Activo", "ACTIVO", None, False),
    ("1.1.01", "Caja y bancos", "ACTIVO", "1", True),
    ("1.1.02", "Cuentas por cobrar clientes", "ACTIVO", "1", True),
    ("1.1.03", "Inventarios", "ACTIVO", "1", False),
    ("1.1.03.01", "Inventario de materia prima", "ACTIVO", "1.1.03", True),
    ("1.1.03.02", "Inventario de insumos y empaques", "ACTIVO", "1.1.03", True),
    ("1.1.03.03", "Productos en proceso", "ACTIVO", "1.1.03", True),
    ("1.1.03.04", "Inventario de producto terminado en planta", "ACTIVO", "1.1.03", True),
    ("1.1.03.05", "Inventario en CEDI", "ACTIVO", "1.1.03", True),
    ("2", "Pasivo", "PASIVO", None, False),
    ("2.1.01", "Cuentas por pagar proveedores externos", "PASIVO", "2", True),
    ("2.1.02", "Cuentas por pagar unidades internas UPEC", "PASIVO", "2", True),
    ("2.1.03", "IVA por pagar", "PASIVO", "2", True),
    ("2.1.04", "Cuentas por pagar transporte", "PASIVO", "2", True),
    ("3", "Patrimonio", "PATRIM", None, False),
    ("3.1.01", "Patrimonio institucional", "PATRIM", "3", True),
    ("4", "Ingresos", "INGRESO", None, False),
    ("4.1.01", "Ventas de almidones", "INGRESO", "4", True),
    ("4.1.02", "Ventas de licores y bebidas", "INGRESO", "4", True),
    ("4.1.03", "Devoluciones en ventas", "INGRESO", "4", True),
    ("4.2.01", "Sobrantes de inventario", "INGRESO", "4", True),
    ("5", "Costos", "COSTO", None, False),
    ("5.1.01", "Costo de ventas", "COSTO", "5", True),
    ("5.2.01", "Mermas de producción", "COSTO", "5", True),
    ("5.2.02", "Faltantes de inventario", "COSTO", "5", True),
    ("6", "Gastos", "GASTO", None, False),
    ("6.1.01", "Gastos de distribución", "GASTO", "6", True),
]

CTA = {
    "CAJA": "1.1.01", "CLIENTES": "1.1.02", "INV_MP": "1.1.03.01", "INV_INS": "1.1.03.02", "PEP": "1.1.03.03",
    "INV_PT": "1.1.03.04", "INV_CEDI": "1.1.03.05", "CXP_EXT": "2.1.01", "CXP_INT": "2.1.02", "IVA": "2.1.03",
    "CXP_TRANSP": "2.1.04", "VTA_ALM": "4.1.01", "VTA_BEB": "4.1.02", "DEVOL": "4.1.03", "SOBRANTE": "4.2.01",
    "COSTO_VTA": "5.1.01", "MERMA": "5.2.01", "FALTANTE": "5.2.02", "DISTRIB": "6.1.01",
}

CUENTA_INVENTARIO_POR_TIPO = {
    Categoria.Tipo.MATERIA_PRIMA: CTA["INV_MP"], Categoria.Tipo.INSUMO: CTA["INV_INS"],
    Categoria.Tipo.EMPAQUE: CTA["INV_INS"], Categoria.Tipo.INTERMEDIO: CTA["PEP"],
    Categoria.Tipo.PRODUCTO_TERMINADO: CTA["INV_PT"],
}


def asegurar_plan_cuentas():
    for codigo, nombre, tipo, padre, mov in PLAN_CUENTAS:
        CuentaContable.objects.update_or_create(codigo=codigo, defaults={
            "nombre": nombre, "tipo": tipo, "acepta_movimiento": mov,
            "padre": CuentaContable.objects.filter(codigo=padre).first() if padre else None})


def cuenta_inventario(lote: Lote):
    return CUENTA_INVENTARIO_POR_TIPO.get(lote.producto.categoria.tipo, CTA["INV_INS"])


def _q(v):
    return Decimal(v).quantize(C, rounding=ROUND_HALF_UP)


@atomico
def crear_asiento(*, user, descripcion, origen, lineas, fecha=None, **refs):
    """
    lineas: [(codigo_cuenta, debe, haber, detalle)]. Valida partida doble, cuentas de movimiento
    y que no haya líneas en cero. Devuelve None si todas las líneas quedan en cero (no hay valor que registrar).
    """
    limpias = [(c, _q(d or 0), _q(h or 0), det) for c, d, h, det in lineas]
    limpias = [x for x in limpias if x[1] or x[2]]
    if not limpias:
        return None
    debe = sum(x[1] for x in limpias)
    haber = sum(x[2] for x in limpias)
    if debe != haber:
        raise ValidationError(f"Asiento descuadrado: debe {debe} ≠ haber {haber}.")
    cuentas = {c.codigo: c for c in CuentaContable.objects.filter(codigo__in=[x[0] for x in limpias])}
    for codigo, *_ in limpias:
        cta = cuentas.get(codigo)
        if not cta:
            raise ValidationError(f"La cuenta {codigo} no existe. Ejecute seed_bakely para cargar el plan de cuentas.")
        if not cta.acepta_movimiento:
            raise ValidationError(f"La cuenta {codigo} es de agrupación y no acepta movimientos.")
    from .auditoria import siguiente_codigo
    asiento = AsientoContable.objects.create(
        numero=siguiente_codigo(AsientoContable, "AS", campo="numero", ancho=5), descripcion=descripcion[:200],
        origen=origen, creado_por=user, **({"fecha": fecha} if fecha else {}), **refs)
    LineaAsiento.objects.bulk_create([
        LineaAsiento(asiento=asiento, cuenta=cuentas[c], debe=d, haber=h, detalle=(det or "")[:160])
        for c, d, h, det in limpias])
    return asiento


# --------------------------------------------------------------------------- por operación
def contabilizar_movimiento(mov: MovimientoKardex):
    """Asiento automático de un movimiento de Kardex valorado. Transferencias no generan asiento."""
    T = MovimientoKardex.Tipo
    if mov.tipo == T.TRANSFERENCIA or mov.costo_unitario is None:
        return None
    valor = mov.valor
    if not valor:
        return None
    lote = mov.lote
    inv = cuenta_inventario(lote)
    det = f"{lote.codigo} · {mov.cantidad} {mov.unidad} × {mov.costo_unitario:.4f}"
    base = {"user": mov.usuario, "fecha": mov.fecha, "movimiento": mov}

    if mov.tipo == T.ENTRADA:
        prov = mov.recepcion.linea.orden.proveedor if mov.recepcion_id else None
        cxp = CTA["CXP_INT"] if prov and prov.tipo == Proveedor.Tipo.INTERNO else CTA["CXP_EXT"]
        return crear_asiento(descripcion=f"Recepción {mov.recepcion.codigo if mov.recepcion_id else ''} · {lote.producto.nombre}",
                             origen="COMPRA", recepcion=mov.recepcion,
                             lineas=[(inv, valor, 0, det), (cxp, 0, valor, prov.nombre if prov else "")], **base)
    if mov.tipo == T.CONSUMO:
        if inv == CTA["PEP"]:
            return None
        return crear_asiento(descripcion=f"Consumo en {mov.orden.codigo} · {lote.producto.nombre}", origen="CONSUMO",
                             orden=mov.orden, lineas=[(CTA["PEP"], valor, 0, det), (inv, 0, valor, det)], **base)
    if mov.tipo == T.PRODUCCION:
        if inv == CTA["PEP"]:
            return None
        return crear_asiento(descripcion=f"Ingreso de producción {mov.orden.codigo} · {lote.codigo}", origen="PRODUCC",
                             orden=mov.orden, lineas=[(inv, valor, 0, det), (CTA["PEP"], 0, valor, det)], **base)
    if mov.tipo == T.MERMA:
        return crear_asiento(descripcion=f"Merma {mov.get_motivo_merma_display()} · {lote.codigo}", origen="MERMA",
                             orden=mov.orden, lineas=[(CTA["MERMA"], valor, 0, det), (inv, 0, valor, det)], **base)
    if mov.tipo == T.AJUSTE:
        if mov.signo > 0:
            lineas = [(inv, valor, 0, det), (CTA["SOBRANTE"], 0, valor, det)]
        else:
            lineas = [(CTA["FALTANTE"], valor, 0, det), (inv, 0, valor, det)]
        return crear_asiento(descripcion=f"Ajuste de inventario · {lote.codigo}", origen="AJUSTE", lineas=lineas, **base)
    if mov.tipo == T.SALIDA:
        if mov.despacho_id and mov.despacho.es_a_cedi:
            return crear_asiento(descripcion=f"Traslado al CEDI {mov.despacho.codigo} · {lote.codigo}", origen="CEDI",
                                 despacho=mov.despacho,
                                 lineas=[(CTA["INV_CEDI"], valor, 0, det), (inv, 0, valor, det)], **base)
        return crear_asiento(descripcion=f"Costo de ventas · {lote.codigo}", origen="COSTOVTA", despacho=mov.despacho,
                             lineas=[(CTA["COSTO_VTA"], valor, 0, det), (inv, 0, valor, det)], **base)
    if mov.tipo == T.DEVOLUCION:
        return crear_asiento(descripcion=f"Reingreso por devolución {mov.reclamo.codigo} · {lote.codigo}",
                             origen="DEVOL", reclamo=mov.reclamo,
                             lineas=[(inv, valor, 0, det), (CTA["COSTO_VTA"], 0, valor, det)], **base)
    return None


def contabilizar_venta(venta, user):
    lineas_ingreso = defaultdict(lambda: CERO)
    for d in venta.pedido.detalles.select_related("producto") if venta.pedido_id else []:
        cta = CTA["VTA_BEB"] if d.producto.linea == "BEBIDA" else CTA["VTA_ALM"]
        lineas_ingreso[cta] += _q(d.subtotal)
    lineas = [(CTA["CLIENTES"], venta.total, 0, venta.cliente.nombre)]
    lineas += [(cta, 0, v, venta.numero) for cta, v in lineas_ingreso.items()]
    if venta.iva:
        lineas.append((CTA["IVA"], 0, venta.iva, venta.numero))
    return crear_asiento(user=user, descripcion=f"Venta {venta.numero} · {venta.cliente.nombre}", origen="VENTA",
                         venta=venta, fecha=venta.fecha, lineas=lineas)


def contabilizar_devolucion_monetaria(reclamo, valor_sin_iva, iva, user, fecha=None):
    total = _q(valor_sin_iva) + _q(iva)
    return crear_asiento(user=user, descripcion=f"Nota de crédito por {reclamo.codigo}", origen="DEVOL", reclamo=reclamo,
                         fecha=fecha,
                         lineas=[(CTA["DEVOL"], valor_sin_iva, 0, reclamo.codigo), (CTA["IVA"], iva, 0, reclamo.codigo),
                                 (CTA["CLIENTES"], 0, total, reclamo.cliente.nombre if reclamo.cliente else "")])


def contabilizar_costo_logistico(despacho, user):
    if not despacho.costo_logistico:
        return None
    if despacho.asientos.filter(origen="LOGIST").exists():
        return None
    return crear_asiento(user=user, descripcion=f"Costo logístico {despacho.codigo}", origen="LOGIST", despacho=despacho,
                         fecha=despacho.fecha_entrega_real,
                         lineas=[(CTA["DISTRIB"], despacho.costo_logistico, 0, despacho.codigo),
                                 (CTA["CXP_TRANSP"], 0, despacho.costo_logistico,
                                  despacho.vehiculo.transportista if despacho.vehiculo else despacho.transportista)])


# --------------------------------------------------------------------------- reportes
def _lineas(desde=None, hasta=None):
    qs = LineaAsiento.objects.filter(asiento__anulado=False)
    if desde:
        qs = qs.filter(asiento__fecha__gte=desde)
    if hasta:
        qs = qs.filter(asiento__fecha__lte=hasta)
    return qs


def saldo_cuenta(codigo, desde=None, hasta=None):
    cta = CuentaContable.objects.get(codigo=codigo)
    agg = _lineas(desde, hasta).filter(cuenta=cta).aggregate(d=Sum("debe"), h=Sum("haber"))
    d, h = agg["d"] or CERO, agg["h"] or CERO
    return (d - h) if cta.naturaleza_deudora else (h - d)


def balance_comprobacion(desde=None, hasta=None):
    filas = []
    agg = (_lineas(desde, hasta).values("cuenta__codigo", "cuenta__nombre", "cuenta__tipo")
           .annotate(d=Sum("debe"), h=Sum("haber")).order_by("cuenta__codigo"))
    td = th = CERO
    for a in agg:
        d, h = a["d"] or CERO, a["h"] or CERO
        td, th = td + d, th + h
        deudora = a["cuenta__tipo"] in ("ACTIVO", "COSTO", "GASTO")
        saldo = d - h
        filas.append({"codigo": a["cuenta__codigo"], "nombre": a["cuenta__nombre"], "tipo": a["cuenta__tipo"],
                      "debe": d, "haber": h, "saldo_deudor": saldo if saldo > 0 else CERO,
                      "saldo_acreedor": -saldo if saldo < 0 else CERO, "naturaleza_deudora": deudora})
    return {"filas": filas, "total_debe": td, "total_haber": th, "cuadra": td == th}


def estado_resultados(desde=None, hasta=None):
    def total(tipo, cod_excluir=()):
        qs = _lineas(desde, hasta).filter(cuenta__tipo=tipo).exclude(cuenta__codigo__in=cod_excluir)
        a = qs.aggregate(d=Sum("debe"), h=Sum("haber"))
        return (a["h"] or CERO) - (a["d"] or CERO)

    ventas = total("INGRESO", (CTA["SOBRANTE"],))
    otros = total("INGRESO") - ventas
    costos = -total("COSTO")
    gastos = -total("GASTO")
    return {"ventas_netas": ventas, "costos": costos, "margen_bruto": ventas - costos, "gastos": gastos,
            "otros_ingresos": otros, "resultado": ventas + otros - costos - gastos}


def libro_mayor(codigo, desde=None, hasta=None):
    cta = CuentaContable.objects.get(codigo=codigo)
    saldo = CERO
    filas = []
    for l in _lineas(desde, hasta).filter(cuenta=cta).select_related("asiento").order_by("asiento__fecha", "id"):
        saldo += (l.debe - l.haber) if cta.naturaleza_deudora else (l.haber - l.debe)
        filas.append({"fecha": l.asiento.fecha, "asiento": l.asiento.numero, "descripcion": l.asiento.descripcion,
                      "detalle": l.detalle, "debe": l.debe, "haber": l.haber, "saldo": saldo})
    return {"cuenta": cta, "filas": filas, "saldo": saldo}


def conciliacion_inventario():
    """
    Compara el saldo contable de cada cuenta de inventario con la valoración del stock físico
    registrado (existencias × costo del lote). Informa lotes sin costo que impiden conciliar.
    """
    valoracion = defaultdict(lambda: CERO)
    sin_costo = []
    for e in Existencia.objects.filter(cantidad__gt=0).select_related("lote__producto__categoria"):
        cta = cuenta_inventario(e.lote)
        if e.lote.costo_unitario is None:
            sin_costo.append({"lote": e.lote.codigo, "cantidad": e.cantidad, "unidad": e.lote.unidad})
            continue
        valoracion[cta] += _q(e.cantidad * e.lote.costo_unitario)
    filas = []
    for clave in ("INV_MP", "INV_INS", "INV_PT"):
        cod = CTA[clave]
        contable = saldo_cuenta(cod)
        fisico = valoracion.get(cod, CERO)
        filas.append({"cuenta": cod, "nombre": CuentaContable.objects.get(codigo=cod).nombre, "contable": contable,
                      "inventario": fisico, "diferencia": contable - fisico,
                     "concilia": abs(contable - fisico) <= TOLERANCIA_REDONDEO})
    pep = saldo_cuenta(CTA["PEP"])
    cedi = saldo_cuenta(CTA["INV_CEDI"])
    movs_sin_costo = MovimientoKardex.objects.filter(costo_unitario__isnull=True).exclude(tipo="TRANSF").count()
    return {
        "filas": filas, "sin_costo": sin_costo, "movimientos_sin_costo": movs_sin_costo,
        "pep": pep, "pep_nota": "Costo consumido por órdenes que aún no se transfiere a producto terminado.",
        "cedi": cedi, "cedi_nota": "Sin inventario físico del CEDI integrado: este saldo no se puede conciliar desde la planta.",
        "concilia": all(f["concilia"] for f in filas) and not sin_costo,
        "tolerancia": TOLERANCIA_REDONDEO,
    }
