"""
Componente transversal · Red de distribución y trazabilidad (QR e ITF-14)

· GTIN-13 / GTIN-14: construcción y validación GS1 (dígito de control módulo 10).
· ITF-14: el GTIN-14 de una presentación logística impreso como código Interleaved 2 of 5.
  Identifica el TIPO de caja; cada caja física (EmpaqueLogistico) lleva además su código y QR,
  que la vinculan con el lote y las unidades contenidas.
  Si se requiere lote dentro del código de barras de la caja, el estándar es GS1-128 con IA (10):
  queda como extensión.
· `resolver_codigo`: un único buscador para QR (token), ITF-14, serial, caja, lote y documentos.
· Trazabilidad hacia atrás (proveedor → recepción → OC → lote MP → orden → PCC) y hacia adelante
  (Kardex → cajas/unidades → despachos → pedidos → clientes → reclamos).
"""
import re
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Count, Q, Sum

from ..models import (
    Despacho, Destino, EmpaqueLogistico, Lote, Modulo, MovimientoKardex, Nivel, OrdenCompra, OrdenProduccion, Pedido,
    PresentacionLogistica, Producto, Proveedor, RecepcionCompra, Reclamo, UnidadSerializada, digito_control_gs1,
    validar_gtin14,
)
from .auditoria import auditar, siguiente_codigo, atomico


# --------------------------------------------------------------------------- GS1
def gtin13_para(producto: Producto) -> str:
    """Asigna un GTIN-13 con el prefijo configurado y la referencia interna del producto (si no tiene)."""
    if producto.gtin13:
        return producto.gtin13
    prefijo = settings.BAKELY["GS1_PREFIJO_EMPRESA"]
    ancho_ref = 12 - len(prefijo)
    base = f"{prefijo}{producto.pk:0{ancho_ref}d}"[:12]
    gtin = base + str(digito_control_gs1(base))
    Producto.objects.filter(pk=producto.pk).update(gtin13=gtin)
    producto.gtin13 = gtin
    return gtin


def gtin14_desde(gtin13: str, indicador: int) -> str:
    if not (1 <= int(indicador) <= 8):
        raise ValidationError("El indicador GS1 de empaque debe estar entre 1 y 8.")
    base = f"{int(indicador)}{gtin13[:12]}"
    return base + str(digito_control_gs1(base))


def es_itf14_valido(codigo: str) -> bool:
    try:
        validar_gtin14(codigo)
        return True
    except ValidationError:
        return False


def obtener_presentacion(producto: Producto, unidades_por_empaque: int, descripcion="", indicador=1, peso_bruto_kg=None):
    gtin14 = gtin14_desde(gtin13_para(producto), indicador)
    pres, _ = PresentacionLogistica.objects.get_or_create(
        producto=producto, indicador=indicador,
        defaults={"gtin14": gtin14, "unidades_por_empaque": unidades_por_empaque, "peso_bruto_kg": peso_bruto_kg,
                  "descripcion": descripcion or f"Caja {unidades_por_empaque} × {producto.presentacion or producto.nombre}"})
    return pres


@atomico
def armar_empaques(user, *, lote: Lote, presentacion: PresentacionLogistica, cantidad_cajas=None, ubicacion=None):
    """
    Agrupa unidades del lote en cajas. Si el lote tiene unidades serializadas libres, se asignan a
    cada caja (trazabilidad botella → caja → lote). Devuelve las cajas creadas.
    """
    from ..permissions import exigir, puede_editar_estacion
    exigir(user, Modulo.TRAZABILIDAD, Nivel.VER)
    exigir(user, Modulo.PRODUCCION, Nivel.CREAR, "Armar cajas ITF-14")
    if not puede_editar_estacion(user, "ENVASADO"):
        raise ValidationError("Las cajas las arma Envasado (o el administrador).")
    if presentacion.producto_id != lote.producto_id:
        raise ValidationError("La presentación no corresponde al producto del lote.")
    por_caja = presentacion.unidades_por_empaque
    ya = lote.empaques.exclude(estado="ANULADO").aggregate(s=Sum("unidades"))["s"] or 0
    disponibles = int(lote.cantidad_inicial) - ya
    maximo = disponibles // por_caja
    cantidad_cajas = maximo if cantidad_cajas is None else int(cantidad_cajas)
    if cantidad_cajas <= 0 or cantidad_cajas > maximo:
        raise ValidationError(f"Se pueden armar hasta {maximo} cajas de {por_caja} con el saldo del lote.")
    ubicacion = ubicacion or (lote.existencias.filter(cantidad__gt=0).first().ubicacion
                              if lote.existencias.filter(cantidad__gt=0).exists() else None)
    libres = list(lote.unidades.filter(empaque__isnull=True, estado="BODEGA").order_by("serial"))
    cajas = []
    for i in range(cantidad_cajas):
        caja = EmpaqueLogistico.objects.create(codigo=siguiente_codigo(EmpaqueLogistico, "CJ"), presentacion=presentacion,
                                               lote=lote, unidades=por_caja, ubicacion=ubicacion, creado_por=user)
        lote_unidades = libres[i * por_caja:(i + 1) * por_caja]
        if lote_unidades:
            UnidadSerializada.objects.filter(pk__in=[u.pk for u in lote_unidades]).update(empaque=caja)
        cajas.append(caja)
    auditar(user, "CREAR", lote, detalle=f"{cantidad_cajas} cajas ITF-14 {presentacion.gtin14}", modulo=Modulo.TRAZABILIDAD)
    return cajas


@atomico
def registrar_escaneo_carga(user, despacho: Despacho, codigo: str):
    """
    Lectura en el andén: el código puede ser la caja (código o QR) o un ITF-14. Con ITF-14 se
    toma la siguiente caja de ese tipo cuyo lote esté en el despacho y aún no se haya escaneado.
    """
    from ..permissions import exigir
    exigir(user, Modulo.DISTRIBUCION, Nivel.MODIFICAR, "Escaneo de carga")
    r = resolver_codigo(codigo)
    lotes = list(despacho.detalles.values_list("lote_id", flat=True))
    caja = None
    if r["tipo"] == "empaque":
        caja = r["objeto"]
    elif r["tipo"] == "itf14":
        caja = (EmpaqueLogistico.objects.filter(presentacion=r["objeto"], lote_id__in=lotes, escaneado_en_carga=False,
                                                estado__in=["BODEGA", "ARMADO"]).order_by("lote__fecha_caducidad", "codigo")
                .first())
        if not caja:
            raise ValidationError(f"No quedan cajas {codigo} pendientes de cargar para los lotes de {despacho.codigo}.")
    else:
        raise ValidationError(f"«{codigo}» no es una caja ni un ITF-14 válido.")
    if caja.lote_id not in lotes:
        raise ValidationError(f"La caja {caja.codigo} es del lote {caja.lote.codigo}, que no está en este despacho.")
    caja.despacho, caja.escaneado_en_carga = despacho, True
    caja.save(update_fields=["despacho", "escaneado_en_carga"])
    auditar(user, "EDITAR", caja, detalle=f"Escaneada en carga de {despacho.codigo}", modulo=Modulo.DISTRIBUCION)
    return caja


# --------------------------------------------------------------------------- resolución de códigos
PATRONES_DOCUMENTO = [
    (re.compile(r"^OC-\d{4}-\d+$", re.I), OrdenCompra, "codigo", "orden_compra"),
    (re.compile(r"^PED-", re.I), Pedido, "codigo", "pedido"),
    (re.compile(r"^DSP-", re.I), Despacho, "codigo", "despacho"),
    (re.compile(r"^OP-[AB]-", re.I), OrdenProduccion, "codigo", "orden_produccion"),
    (re.compile(r"^REC-", re.I), RecepcionCompra, "codigo", "recepcion"),
    (re.compile(r"^RCL-", re.I), Reclamo, "codigo", "reclamo"),
    (re.compile(r"^CJ-", re.I), EmpaqueLogistico, "codigo", "empaque"),
]


def resolver_codigo(codigo: str):
    """
    Devuelve {"tipo", "objeto", "lote", "codigo"}; tipo ∈ lote, unidad, empaque, itf14, gtin13 o un
    documento (orden_compra, pedido, …). tipo = None si no se encuentra.
    Acepta también la URL completa leída de un QR (…/trazabilidad/<uuid>/).
    """
    texto = (codigo or "").strip()
    m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", texto, re.I)
    if m:
        token = uuid.UUID(m.group(0))
        for modelo, tipo in ((UnidadSerializada, "unidad"), (EmpaqueLogistico, "empaque"), (Lote, "lote")):
            obj = modelo.objects.filter(qr_token=token).first()
            if obj:
                return {"tipo": tipo, "objeto": obj, "lote": obj if tipo == "lote" else obj.lote, "codigo": texto}
    limpio = re.sub(r"[\s\-]", "", texto) if re.fullmatch(r"[\d\s\-]+", texto) else texto
    if limpio.isdigit() and len(limpio) == 14:
        if not es_itf14_valido(limpio):
            return {"tipo": None, "objeto": None, "lote": None, "codigo": texto,
                    "error": "Dígito de control ITF-14 inválido: revise la lectura."}
        pres = PresentacionLogistica.objects.filter(gtin14=limpio).select_related("producto").first()
        return {"tipo": "itf14" if pres else None, "objeto": pres, "lote": None, "codigo": limpio,
                **({} if pres else {"error": "ITF-14 válido pero no registrado en BAKELY."})}
    if limpio.isdigit() and len(limpio) == 13:
        prod = Producto.objects.filter(gtin13=limpio).first()
        return {"tipo": "gtin13" if prod else None, "objeto": prod, "lote": None, "codigo": limpio}
    for patron, modelo, campo, tipo in PATRONES_DOCUMENTO:
        if patron.search(texto):
            obj = modelo.objects.filter(**{f"{campo}__iexact": texto}).first()
            if obj:
                return {"tipo": tipo, "objeto": obj, "lote": getattr(obj, "lote", None) if tipo == "empaque" else None,
                        "codigo": texto}
    u = UnidadSerializada.objects.filter(serial__iexact=texto).select_related("lote").first()
    if u:
        return {"tipo": "unidad", "objeto": u, "lote": u.lote, "codigo": texto}
    lote = Lote.objects.filter(codigo__iexact=texto).first()
    if lote:
        return {"tipo": "lote", "objeto": lote, "lote": lote, "codigo": texto}
    return {"tipo": None, "objeto": None, "lote": None, "codigo": texto}


# --------------------------------------------------------------------------- consultas de trazabilidad
def trazabilidad_atras(lote: Lote, _visitados=None):
    """Árbol de origen: lote → orden/etapas/PCC → lotes de insumo → recepción → OC → proveedor."""
    _visitados = _visitados or set()
    if lote.pk in _visitados:
        return {"lote": lote, "ciclo": True}
    _visitados.add(lote.pk)
    rec = getattr(lote, "recepcion", None)
    nodo = {
        "lote": lote,
        "producto": lote.producto,
        "proveedor": lote.proveedor_ref or (rec.linea.orden.proveedor if rec else None),
        "proveedor_texto": lote.proveedor,
        "recepcion": rec,
        "orden_compra": rec.linea.orden if rec else None,
        "orden": lote.orden,
        "etapas": list(lote.orden.registros.select_related("registrado_por").order_by("fecha")) if lote.orden else [],
        "pcc": [r for r in (lote.orden.registros.all() if lote.orden else []) if r.control != "GEN"],
        "insumos": [trazabilidad_atras(o, _visitados) for o in lote.lotes_origen.select_related("producto")],
        "balance": lote.orden.balance_materia() if lote.orden else None,
    }
    return nodo


def trazabilidad_adelante(lote: Lote):
    """Destino: movimientos, cajas, unidades, despachos, pedidos, clientes, reclamos y lotes derivados."""
    movimientos = lote.movimientos.select_related("ubicacion_origen", "ubicacion_destino", "despacho", "pedido",
                                                  "usuario").order_by("fecha")
    despachos = Despacho.objects.filter(Q(detalles__lote=lote) | Q(movimientos__lote=lote)).distinct() \
        .select_related("destino", "destino__cliente").prefetch_related("pedidos__cliente")
    pedidos = Pedido.objects.filter(Q(detalles__detalles_despacho__lote=lote) | Q(movimientos__lote=lote)).distinct() \
        .select_related("cliente")
    clientes = {p.cliente for p in pedidos if p.cliente}
    for d in despachos:
        if d.destino and d.destino.cliente:
            clientes.add(d.destino.cliente)
    return {
        "lote": lote,
        "movimientos": list(movimientos),
        "existencias": list(lote.existencias.filter(cantidad__gt=0).select_related("ubicacion")),
        "cajas": list(lote.empaques.select_related("presentacion", "despacho", "ubicacion")),
        "unidades": {"total": lote.unidades.count(),
                     "por_estado": dict(lote.unidades.values_list("estado").annotate(n=Count("id")))},
        "despachos": list(despachos),
        "destinos": sorted({str(d.destino) for d in despachos if d.destino}),
        "pedidos": list(pedidos),
        "clientes": sorted(clientes, key=lambda c: c.nombre),
        "reclamos": list(lote.reclamos.all()),
        "derivados": list(lote.lotes_derivados.select_related("producto")),
        "ventas": [p.venta for p in pedidos if hasattr(p, "venta")],
    }


def red_distribucion():
    """Nodos y flujos reales: proveedores → planta → CEDI / clientes."""
    proveedores = (Proveedor.objects.filter(activo=True)
                   .annotate(recepciones=Count("ordenes_compra__detalles__recepciones", distinct=True),
                             kg=Sum("ordenes_compra__detalles__recepciones__cantidad_aceptada"))
                   .order_by("-recepciones", "nombre"))
    destinos = (Destino.objects.filter(activo=True)
                .annotate(despachos_n=Count("despachos", distinct=True),
                          entregados=Count("despachos", filter=Q(despachos__estado__in=["ENTREGADO", "CONFIRMADO"]),
                                           distinct=True))
                .order_by("tipo", "-despachos_n"))
    return {"proveedores": list(proveedores), "destinos": list(destinos),
            "planta": settings.BAKELY["PLANTA_NOMBRE"]}
