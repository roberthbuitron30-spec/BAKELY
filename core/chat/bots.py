"""
Asistentes por módulo (texto y voz) + asistente para clientes.

Cada bot sabe hacer, con datos reales del sistema y respetando permisos:
  1. Registrar lecturas  → propone la acción, pide confirmación («sí» / «no») y la ejecuta con el
                            mismo servicio que la pantalla (permisos, Kardex, auditoría).
  2. Filtrar registros   → por estado, fecha, proveedor, cliente, lote, vehículo, rol, cuenta…
  3. Buscar lotes        → por código / QR / ITF-14 / producto / estado, con trazabilidad y rendimiento.
  4. Buscar registros    → documentos y maestros propios del módulo.
Además: «indicadores» (KPI del módulo) y «ayuda».

La respuesta es un dict: texto, voz (frase corta para leer en voz alta), tabla, enlaces, pendiente.
"""
import re
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone

from ..models import (
    AsientoContable, Cliente, CuentaContable, DetalleOrdenCompra, Despacho, Destino, Equipo, EmpaqueLogistico, Existencia,
    LineaAsiento, Lote, Modulo, Nivel, OrdenCompra, OrdenProduccion, Pedido, Producto, Proveedor, Reclamo,
    RegistroAuditoria, Rol, UbicacionWMS, Zona,
)
from ..permissions import puede
from ..services import trazabilidad as traz
from ..services.analitica import resumen_kpis
from ..services.auditoria import auditar
from .nlu import analizar, coincide_nombre, normalizar

MAX_FILAS = 15
NOMBRE_VAR = {"TEMP": "temperatura", "PH": "pH", "BRIX": "Brix", "DENS": "densidad", "ABV": "% de alcohol",
              "TVAP": "temperatura de vapor", "HUM": "humedad", "NIVEL": "nivel", "PRES": "presión"}


IGNORAR = {"para", "con", "como", "solo", "tapa", "seleccionada", "artesanal", "andino", "andina", "andinas"}


def productos_mencionados(texto, qs=None):
    """Productos cuyo nombre comparte más palabras con el texto (empates incluidos)."""
    puntajes = []
    for p in (qs if qs is not None else Producto.objects.all()):
        palabras = [w for w in re.findall(r"[a-z]+", normalizar(p.nombre)) if len(w) >= 4 and w not in IGNORAR]
        n = sum(1 for w in palabras if re.search(rf"\b{w}", texto))
        if n:
            puntajes.append((n, p))
    if not puntajes:
        return []
    mejor = max(n for n, _ in puntajes)
    return [p for n, p in puntajes if n == mejor]


def num(v, dec=2):
    if v is None:
        return "—"
    s = f"{Decimal(v):,.{dec}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def fecha(d):
    if not d:
        return "—"
    if hasattr(d, "hour"):
        return timezone.localtime(d).strftime("%d/%m/%Y %H:%M")
    return d.strftime("%d/%m/%Y")


def respuesta(texto, voz=None, tabla=None, enlaces=None, pendiente=False, intencion="", datos=None):
    return {"texto": texto, "voz": voz or texto.split("\n")[0][:240], "tabla": tabla, "enlaces": enlaces or [],
            "pendiente": pendiente, "intencion": intencion, "datos": datos}


def url(nombre, *args, **params):
    try:
        base = reverse(nombre, args=args)
    except Exception:
        return ""
    params = {k: v for k, v in params.items() if v not in (None, "")}
    return base + ("?" + urlencode(params) if params else "")


# =============================================================================
class Bot:
    modulo = None
    titulo = "Asistente"
    ejemplos = []
    estados = {}           # sinónimo normalizado → valor de estado
    escribe = True         # False: el bot solo consulta

    def __init__(self, user):
        self.user = user

    # ------------------------------------------------------------------ entrada
    def responder(self, texto, conversacion):
        if self.modulo and not puede(self.user, self.modulo, Nivel.VER):
            return respuesta("Tu usuario no tiene acceso a este módulo.", intencion="denegado")
        a = analizar(texto)
        pendiente = conversacion.accion_pendiente
        if pendiente:
            conversacion.accion_pendiente = None
            conversacion.save(update_fields=["accion_pendiente"])
            if a.intencion == "confirmar":
                return self._ejecutar(pendiente)
            if a.intencion == "cancelar":
                return respuesta("Listo, no registré nada.", intencion="cancelar")
        if a.intencion == "confirmar":
            return respuesta("No hay ninguna acción esperando confirmación.", intencion="confirmar")
        if a.intencion == "cancelar":
            return respuesta("No hay nada que cancelar.", intencion="cancelar")
        if a.intencion == "kpi" and a.codigos:
            a.intencion = "buscar_lote"
        manejadores = {"ayuda": self.ayuda, "kpi": self.kpis, "registrar": self.registrar,
                       "leer_codigo": self.leer_codigo, "buscar_lote": self.buscar_lote, "filtrar": self.filtrar,
                       "buscar": self.buscar}
        try:
            r = manejadores[a.intencion](a)
        except (PermissionDenied, ValidationError) as e:
            r = respuesta("No se pudo: " + "; ".join(getattr(e, "messages", [str(e)])), intencion="error")
        if isinstance(r, dict) and r.get("accion"):
            conversacion.accion_pendiente = r.pop("accion")
            conversacion.save(update_fields=["accion_pendiente"])
            r["pendiente"] = True
        return r

    def _ejecutar(self, accion):
        metodo = getattr(self, f"ejecutar_{accion['tipo']}", None)
        if not metodo:
            return respuesta("Esa acción ya no está disponible.", intencion="error")
        try:
            r = metodo(**accion["params"])
            auditar(self.user, "ASISTENTE", r.pop("objeto", None), detalle=f"Asistente {self.modulo}: {accion['resumen']}"[:255],
                    modulo=self.modulo or "")
            r["intencion"] = "ejecutado"
            return r
        except (PermissionDenied, ValidationError) as e:
            return respuesta("No se registró: " + "; ".join(getattr(e, "messages", [str(e)])), intencion="error")

    def proponer(self, tipo, params, resumen):
        return {**respuesta(f"Voy a registrar: {resumen}. ¿Confirmas? Responde «sí» o «no».",
                            voz=f"Voy a registrar {resumen}. ¿Confirmas?", intencion="registrar"),
                "accion": {"tipo": tipo, "params": params, "resumen": resumen}}

    # ------------------------------------------------------------------ comunes
    def ayuda(self, a=None):
        texto = f"Soy el {self.titulo}. Puedes escribirme o hablarme. Por ejemplo:\n" + \
                "\n".join(f"• {e}" for e in self.ejemplos)
        if not self.escribe:
            texto += "\nEn este módulo solo consulto; los registros se hacen en la pantalla correspondiente."
        return respuesta(texto, voz=f"Soy el {self.titulo}. Te muestro ejemplos de lo que puedo hacer.",
                         intencion="ayuda")

    def kpis(self, a):
        if not self.modulo:
            return self.ayuda()
        inds = resumen_kpis(self.modulo, a.desde, a.hasta)
        filas = [[i["nombre"], f"{num(i['valor'], 1) if isinstance(i['valor'], (int, float, Decimal)) else i['valor']} "
                  f"{i['unidad']}".strip() if i["disponible"] else "Sin dato", i["motivo"] or ""] for i in inds]
        disponibles = [f"{f[0]}: {f[1]}" for f in filas if f[1] != "Sin dato"][:3]
        rango = a.rango_texto or "los últimos 90 días"
        return respuesta(f"Indicadores de {rango}.", voz=f"Indicadores de {rango}. " + ". ".join(disponibles),
                         tabla={"columnas": ["Indicador", "Valor", "Observación"], "filas": filas}, intencion="kpi",
                         enlaces=[{"texto": "Abrir analítica", "url": url("core:analitica", modulo=self.modulo)}])

    def leer_codigo(self, a):
        if not a.codigos:
            return self.buscar(a)
        r = traz.resolver_codigo(a.codigos[0])
        if r.get("error"):
            return respuesta(r["error"], intencion="leer_codigo")
        if r["tipo"] in ("lote", "unidad", "empaque", "itf14"):
            return self.buscar_lote(a)
        if r["tipo"] is None:
            return respuesta(f"No encontré «{a.codigos[0]}» en BAKELY. Revisa que el código esté completo.",
                             intencion="leer_codigo")
        return self.describir_documento(r)

    def describir_documento(self, r):
        obj = r["objeto"]
        enlace = obj.get_absolute_url() if hasattr(obj, "get_absolute_url") else ""
        estado = obj.get_estado_display() if hasattr(obj, "get_estado_display") else ""
        return respuesta(f"{r['tipo'].replace('_', ' ').capitalize()} {obj}: {estado}.", intencion="leer_codigo",
                         enlaces=[{"texto": "Abrir", "url": enlace}] if enlace else [])

    def buscar_lote(self, a):
        lotes = self._lotes_desde(a)
        if not lotes:
            return respuesta("No encontré lotes con esos datos. Prueba con el código del lote, el QR, el ITF-14 o "
                             "el nombre del producto.", intencion="buscar_lote")
        if len(lotes) == 1:
            return self.ficha_lote(lotes[0])
        filas = [[l.codigo, l.producto.nombre, l.get_estado_display(), f"{num(l.stock_actual, 1)} {l.unidad}",
                  fecha(l.fecha_caducidad)] for l in lotes[:MAX_FILAS]]
        return respuesta(f"Encontré {len(lotes)} lotes.", tabla={"columnas": ["Lote", "Producto", "Estado", "Stock",
                                                                            "Caduca"], "filas": filas},
                         intencion="buscar_lote", datos={"lotes": [l.codigo for l in lotes[:MAX_FILAS]]})

    def _lotes_desde(self, a):
        lotes = []
        for c in a.codigos:
            r = traz.resolver_codigo(c)
            if r["tipo"] == "itf14":
                ids = EmpaqueLogistico.objects.filter(presentacion=r["objeto"]).values_list("lote_id", flat=True)
                lotes += list(Lote.objects.filter(pk__in=ids).select_related("producto"))
            elif r.get("lote"):
                lotes.append(r["lote"])
        if lotes or a.codigos:
            return list(dict.fromkeys(lotes))
        qs = Lote.objects.select_related("producto")
        productos = productos_mencionados(a.texto) if not a.tiene("lotes que", "todos los lotes") else []
        if productos:
            qs = qs.filter(producto__in=productos)
        estado = self._estado_lote(a)
        if estado:
            qs = qs.filter(estado=estado)
        if a.tiene("terminado", "producto terminado"):
            qs = qs.filter(tipo="PT")
        if a.tiene("materia prima"):
            qs = qs.filter(tipo="MP")
        if a.tiene("caduc", "vence", "vencer"):
            qs = (qs.filter(fecha_caducidad__isnull=False, existencias__cantidad__gt=0,
                            fecha_caducidad__lte=timezone.localdate() + timedelta(days=60))
                  .distinct().order_by("fecha_caducidad"))
        if a.desde:
            qs = qs.filter(fecha_elaboracion__range=(a.desde.date(), a.hasta.date()))
        if not (productos or estado or a.desde or a.tiene("terminado", "materia prima", "caduc", "vence")):
            return []
        return list(qs[:50])

    @staticmethod
    def _estado_lote(a):
        mapa = {"cuarentena": "CUARENTENA", "liberad": "LIBERADO", "retenid": "RETENIDO", "rechazad": "RECHAZADO",
                "agotad": "AGOTADO"}
        return next((v for k, v in mapa.items() if k in a.texto), None)

    def ficha_lote(self, lote):
        atras = traz.trazabilidad_atras(lote)
        adelante = traz.trazabilidad_adelante(lote)
        lineas = [f"Lote {lote.codigo} · {lote.producto.nombre} · {lote.get_estado_display()}.",
                  f"Stock actual {num(lote.stock_actual, 1)} {lote.unidad} de {num(lote.cantidad_inicial, 1)} iniciales."]
        if lote.fecha_caducidad:
            lineas.append(f"Caduca el {fecha(lote.fecha_caducidad)}.")
        if atras["proveedor"]:
            lineas.append(f"Proveedor: {atras['proveedor'].nombre}"
                          + (f" (OC {atras['orden_compra'].codigo})" if atras["orden_compra"] else "") + ".")
        if atras["orden"]:
            b = atras["balance"] or {}
            r = f"Orden {atras['orden'].codigo}"
            if b.get("rendimiento_pct") is not None:
                r += f": rendimiento {num(b['rendimiento_pct'], 1)} %, merma {num(b['merma_pct'], 1)} %"
            elif b.get("recuperacion_corazon_pct") is not None:
                r += f": recuperación de alcohol en corazón {num(b['recuperacion_corazon_pct'], 1)} %"
            lineas.append(r + ".")
            pcc = [f"{p.control} {'conforme' if p.conforme else 'NO conforme'}" for p in atras["pcc"]]
            if pcc:
                lineas.append("Controles: " + ", ".join(pcc) + ".")
        if atras["insumos"]:
            lineas.append("Insumos: " + ", ".join(i["lote"].codigo for i in atras["insumos"]) + ".")
        cajas = adelante["cajas"]
        if cajas:
            lineas.append(f"{len(cajas)} cajas ITF-14 {cajas[0].itf14}.")
        if adelante["unidades"]["total"]:
            lineas.append(f"{adelante['unidades']['total']} unidades con QR propio.")
        if adelante["destinos"]:
            lineas.append("Despachado a: " + ", ".join(adelante["destinos"]) + ".")
        if adelante["reclamos"]:
            lineas.append(f"{len(adelante['reclamos'])} reclamo(s) asociados.")
        enlaces = [{"texto": "Ficha del lote", "url": url("core:lote_detalle", lote.codigo)},
                   {"texto": "Trazabilidad completa", "url": url("core:trazabilidad_interna", codigo=lote.codigo)}]
        return respuesta("\n".join(lineas), voz=" ".join(lineas[:3]), enlaces=enlaces, intencion="buscar_lote",
                         datos={"lote": lote.codigo})

    def filtrar(self, a):
        return self.buscar(a)

    def buscar(self, a):
        if a.codigos:
            return self.leer_codigo(a)
        return respuesta("No entendí la consulta. " + self.ayuda()["texto"], voz="No entendí. Te muestro ejemplos.",
                         intencion="desconocido")

    def registrar(self, a):
        if not self.escribe:
            return respuesta("Desde este asistente solo consulto. Usa la pantalla del módulo para registrar.",
                             intencion="registrar")
        return respuesta("No reconocí qué registrar. " + self.ayuda()["texto"], intencion="registrar")

    def _estado(self, a):
        return next((v for k, v in self.estados.items() if k in a.texto), None)


# =============================================================================
# 1 · ABASTECIMIENTO
# =============================================================================
class BotAbastecimiento(Bot):
    modulo = Modulo.ABASTECIMIENTO
    titulo = "asistente de Abastecimiento"
    ejemplos = [
        "Muestra las órdenes de compra pendientes de la Granja Experimental",
        "Órdenes de compra recibidas el mes pasado",
        "Registra la recepción de OC-2611-0004: 1500 kg, rechazo 20, humedad 78, impurezas 2, materia seca 21",
        "¿Qué hay que comprar?",
        "Busca el lote de papa en cuarentena",
        "Indicadores de proveedores de este mes",
    ]
    estados = {"borrador": "BORRADOR", "aprobad": "APROBADA", "emitid": "APROBADA", "parcial": "PARCIAL",
               "recibid": "RECIBIDA", "cerrad": "CERRADA", "anulad": "ANULADA"}

    def filtrar(self, a):
        if a.tiene("comprar", "necesidad", "reponer"):
            return self._necesidades()
        if a.tiene("proveedor") and not a.tiene("orden", "oc", "compra"):
            return self._proveedores(a)
        qs = OrdenCompra.objects.select_related("proveedor")
        estado = self._estado(a)
        if a.tiene("pendiente", "abierta"):
            qs = qs.filter(estado__in=["BORRADOR", "APROBADA", "PARCIAL"])
        elif estado:
            qs = qs.filter(estado=estado)
        provs = [p for p in Proveedor.objects.all() if coincide_nombre(a.texto, p.nombre)]
        if provs:
            qs = qs.filter(proveedor__in=provs)
        if a.tiene("interno"):
            qs = qs.filter(proveedor__tipo="INTERNO")
        if a.tiene("externo"):
            qs = qs.filter(proveedor__tipo="EXTERNO")
        if a.desde:
            qs = qs.filter(fecha_emision__range=(a.desde.date(), a.hasta.date()))
        ocs = list(qs[:MAX_FILAS])
        filas = [[o.codigo, o.proveedor.nombre, o.get_estado_display(), fecha(o.fecha_emision),
                  fecha(o.fecha_entrega_prometida), f"$ {num(o.total)}"] for o in ocs]
        texto = f"{qs.count()} órdenes de compra" + (f" ({a.rango_texto})" if a.rango_texto else "") + "."
        return respuesta(texto, tabla={"columnas": ["OC", "Proveedor", "Estado", "Emitida", "Prometida", "Total"],
                                       "filas": filas}, intencion="filtrar",
                         enlaces=[{"texto": "Abrir con este filtro", "url": url(
                             "core:abastecimiento", estado=estado or ("PEND" if a.tiene("pendiente") else ""),
                             proveedor=provs[0].pk if provs else "")}])

    def _necesidades(self):
        from ..services.abastecimiento import necesidades_de_compra
        filas = [[n["producto"].nombre, f"{num(n['comprar'], 1)} {n['producto'].unidad_medida}",
                  f"{num(n['stock'], 1)}", f"{num(n['en_camino'], 1)}", "; ".join(n["motivos"])]
                 for n in necesidades_de_compra()]
        if not filas:
            return respuesta("No hay necesidades de compra: el stock y las OC abiertas cubren producción y mínimos.",
                             intencion="filtrar")
        return respuesta(f"Hay {len(filas)} insumos por comprar.", intencion="filtrar",
                         tabla={"columnas": ["Insumo", "Comprar", "Stock", "En camino", "Motivo"], "filas": filas})

    def _proveedores(self, a):
        qs = Proveedor.objects.filter(activo=True)
        if a.tiene("interno"):
            qs = qs.filter(tipo="INTERNO")
        if a.tiene("externo"):
            qs = qs.filter(tipo="EXTERNO")
        filas = [[p.codigo, p.nombre, p.get_tipo_display(), p.ciudad, p.lead_time_acordado_dias or "—"] for p in qs]
        return respuesta(f"{len(filas)} proveedores.", intencion="filtrar",
                         tabla={"columnas": ["Código", "Nombre", "Tipo", "Ciudad", "Lead time acordado"], "filas": filas})

    def describir_documento(self, r):
        if r["tipo"] == "orden_compra":
            oc = r["objeto"]
            filas = [[d.producto.nombre, num(d.cantidad, 1), num(d.cantidad_recibida, 1), f"$ {num(d.costo_unitario, 4)}"]
                     for d in oc.detalles.select_related("producto")]
            return respuesta(f"{oc.codigo} de {oc.proveedor.nombre}: {oc.get_estado_display()}, entrega prometida "
                             f"{fecha(oc.fecha_entrega_prometida)}, total $ {num(oc.total)}.", intencion="leer_codigo",
                             tabla={"columnas": ["Insumo", "Pedido", "Recibido", "Costo"], "filas": filas},
                             enlaces=[{"texto": "Abrir OC", "url": oc.get_absolute_url()}])
        return super().describir_documento(r)

    def registrar(self, a):
        oc = next((traz.resolver_codigo(c)["objeto"] for c in a.codigos
                   if traz.resolver_codigo(c)["tipo"] == "orden_compra"), None)
        if not oc:
            return respuesta("Indica la orden de compra, por ejemplo: «registra la recepción de OC-2611-0004: 1500 kg».",
                             intencion="registrar")
        linea = next((d for d in oc.detalles.select_related("producto") if d.pendiente > 0), None)
        if not linea:
            return respuesta(f"{oc.codigo} no tiene cantidades pendientes.", intencion="registrar")
        cantidad = a.cantidades[0][0] if a.cantidades else (a.numeros[0] if a.numeros else None)
        if not cantidad:
            return respuesta(f"¿Cuánto llegó? Quedan {num(linea.pendiente, 1)} {linea.producto.unidad_medida} pendientes.",
                             intencion="registrar")
        rechazo = Decimal("0")
        m = re.search(r"rechaz\w*\s*(?:de\s*)?(\d+(?:\.\d+)?)", a.texto)
        if m:
            rechazo = Decimal(m.group(1))
        insp = {"humedad_pct": a.variables.get("HUM"), "impurezas_pct": a.variables.get("IMPUREZAS"),
                "materia_seca_pct": a.variables.get("MATERIA_SECA")}
        insp = {k: float(v) for k, v in insp.items() if v is not None}
        from ..services.inventario import ubicacion_por_defecto
        ub = ubicacion_por_defecto(linea.producto)
        resumen = (f"recepción de {num(cantidad, 1)} {linea.producto.unidad_medida} de {linea.producto.nombre} "
                   f"para {oc.codigo}" + (f", rechazo {num(rechazo, 1)}" if rechazo else "")
                   + (", inspección " + ", ".join(f"{k.split('_')[0]} {v}" for k, v in insp.items()) if insp else "")
                   + f", en {ub}")
        return self.proponer("recepcion", {"linea": linea.pk, "cantidad": str(cantidad), "rechazo": str(rechazo),
                                           "inspeccion": insp, "ubicacion": ub.pk}, resumen)

    def ejecutar_recepcion(self, linea, cantidad, rechazo, inspeccion, ubicacion):
        from ..services.abastecimiento import recibir_linea
        rec = recibir_linea(self.user, DetalleOrdenCompra.objects.get(pk=linea), cantidad_recibida=Decimal(cantidad),
                            cantidad_rechazada=Decimal(rechazo), ubicacion=UbicacionWMS.objects.get(pk=ubicacion),
                            inspeccion=inspeccion)
        estado = "conforme" if rec.conforme else "con desviaciones (" + "; ".join(rec.desviaciones) + ")"
        lote = f" Lote {rec.lote.codigo} en {rec.lote.get_estado_display().lower()}." if rec.lote else ""
        r = respuesta(f"Recepción {rec.codigo} registrada, {estado}.{lote}",
                      enlaces=[{"texto": "Abrir OC", "url": rec.linea.orden.get_absolute_url()}])
        r["objeto"] = rec
        return r

    def buscar(self, a):
        if a.codigos:
            return self.leer_codigo(a)
        provs = [p for p in Proveedor.objects.all() if coincide_nombre(a.texto, p.nombre)]
        if provs:
            p = provs[0]
            ocs = p.ordenes_compra.order_by("-fecha_emision")[:5]
            return respuesta(f"{p.nombre} ({p.get_tipo_display()}), {p.ciudad}. Lead time acordado: "
                             f"{p.lead_time_acordado_dias or 'sin dato'} días.", intencion="buscar",
                             tabla={"columnas": ["OC", "Estado", "Emitida", "Total"],
                                    "filas": [[o.codigo, o.get_estado_display(), fecha(o.fecha_emision), f"$ {num(o.total)}"]
                                              for o in ocs]})
        if a.tiene("comprar", "necesidad"):
            return self._necesidades()
        return self.filtrar(a) if a.tiene("orden", "compra", "oc") else super().buscar(a)


# =============================================================================
# 2 · PRODUCCIÓN
# =============================================================================
class BotProduccion(Bot):
    modulo = Modulo.PRODUCCION
    titulo = "asistente de Producción"
    ejemplos = [
        "Registra pH 3,9 y temperatura 24 en TQ-01",
        "Muestra las órdenes en proceso de licores",
        "Órdenes cerradas el mes pasado",
        "Busca el lote PT-ALM-2611-0005",
        "Lotes de aguardiente en cuarentena",
        "¿Cómo vamos en rendimiento y cumplimiento del plan?",
    ]
    estados = {"planificad": "PLAN", "en proceso": "PROC", "proceso": "PROC", "pausad": "PAUSA", "cerrad": "CERRADA",
               "anulad": "ANULADA"}

    def filtrar(self, a):
        if a.tiene("lote") and not a.tiene("orden"):
            return self.buscar_lote(a)
        qs = OrdenProduccion.objects.select_related("producto", "equipo")
        estado = self._estado(a)
        if estado:
            qs = qs.filter(estado=estado)
        elif a.tiene("activa", "pendiente", "abierta"):
            qs = qs.filter(estado__in=["PLAN", "PROC", "PAUSA"])
        if a.tiene("almidon", "linea a"):
            qs = qs.filter(linea="ALMIDON")
        if a.tiene("licor", "bebida", "aguardiente", "cerveza", "linea b"):
            qs = qs.filter(linea="BEBIDA")
        productos = productos_mencionados(a.texto, Producto.objects.filter(categoria__tipo="PT"))
        if productos:
            qs = qs.filter(producto__in=productos)
        if a.desde:
            qs = qs.filter(fecha_planificada__range=(a.desde.date(), a.hasta.date()))
        filas = [[o.codigo, o.producto.nombre, o.get_estado_display(), f"{num(o.cantidad_planificada, 0)} {o.unidad}",
                  f"{num(o.cantidad_ejecutada, 0)}", f"{num(o.cumplimiento_pct, 0)} %"] for o in qs[:MAX_FILAS]]
        return respuesta(f"{qs.count()} órdenes de producción.", intencion="filtrar",
                         tabla={"columnas": ["Orden", "Producto", "Estado", "Plan", "Ejecutado", "Cumpl."], "filas": filas},
                         enlaces=[{"texto": "Abrir órdenes", "url": url("core:ordenes", estado=estado or "")}])

    def registrar(self, a):
        equipo = None
        for c in a.codigos:
            equipo = Equipo.objects.filter(codigo__iexact=c).first() or equipo
        if not equipo:
            equipo = next((e for e in Equipo.objects.all() if normalizar(e.codigo) in a.texto), None)
        validas = {k: v for k, v in a.variables.items() if k in ("TEMP", "PH", "BRIX", "DENS", "ABV", "TVAP", "HUM",
                                                                 "NIVEL", "PRES")}
        if not equipo or not validas:
            return respuesta("Dime el equipo y la lectura, por ejemplo: «registra pH 3,9 y temperatura 24 en TQ-01».",
                             intencion="registrar")
        from ..permissions import puede_editar_estacion
        from ..services.iot import validar_rango_fisico
        for k, v in validas.items():
            validar_rango_fisico(k, v)  # ValidationError → «No se pudo: …», sin proponer nada
        if not puede_editar_estacion(self.user, equipo.estacion):
            return respuesta(f"{equipo.codigo} pertenece a {equipo.get_estacion_display()}; tu usuario solo registra "
                             f"lecturas de su estación.", intencion="denegado")
        resumen = ", ".join(f"{NOMBRE_VAR.get(k, k)} {num(v, 2)}" for k, v in validas.items()) + f" en {equipo.codigo}"
        return self.proponer("lectura", {"equipo": equipo.pk, "variables": {k: str(v) for k, v in validas.items()}},
                             resumen)

    def ejecutar_lectura(self, equipo, variables):
        from ..services.produccion import registrar_lectura_manual
        eq = Equipo.objects.get(pk=equipo)
        partes, alertas, ultima = [], [], None
        for var, val in variables.items():
            ultima = registrar_lectura_manual(self.user, equipo=eq, variable=var, valor=Decimal(val))
            partes.append(f"{NOMBRE_VAR.get(var, var)} {num(ultima.valor, 2)}")
            if ultima.fuera_de_rango:
                lo, hi = eq.limites.get(var)
                alertas.append(f"{NOMBRE_VAR.get(var, var)} fuera del rango {num(lo, 1)}–{num(hi, 1)}")
        texto = f"Lecturas registradas en {eq.codigo}: {', '.join(partes)}."
        if alertas:
            texto += " Atención: " + "; ".join(alertas) + "."
        r = respuesta(texto, enlaces=[{"texto": "Tablero", "url": url("core:planta_dashboard")}])
        r["objeto"] = ultima
        return r

    def describir_documento(self, r):
        if r["tipo"] == "orden_produccion":
            o = r["objeto"]
            b = o.balance_materia()
            texto = (f"{o.codigo} · {o.producto.nombre}: {o.get_estado_display()}, etapa {o.get_etapa_actual_display()}. "
                     f"Plan {num(o.cantidad_planificada, 0)}, ejecutado {num(o.cantidad_ejecutada, 0)} {o.unidad}.")
            if b.get("rendimiento_pct") is not None:
                texto += f" Rendimiento {num(b['rendimiento_pct'], 1)} %, merma {num(b['merma_pct'], 1)} %."
            return respuesta(texto, intencion="leer_codigo", enlaces=[{"texto": "Abrir eBR", "url": o.get_absolute_url()}])
        return super().describir_documento(r)

    def buscar(self, a):
        if a.codigos:
            return self.leer_codigo(a)
        if a.tiene("orden"):
            return self.filtrar(a)
        if a.tiene("lote") or self._lotes_desde(a):
            return self.buscar_lote(a)
        return super().buscar(a)


# =============================================================================
# 3 · INVENTARIOS
# =============================================================================
class BotInventarios(Bot):
    modulo = Modulo.INVENTARIOS
    titulo = "asistente de Inventarios"
    ejemplos = [
        "Registra conteo del lote PT-ALM-2611-0005: 48 kg",
        "¿Qué productos están bajo el mínimo?",
        "Muestra las existencias en ZONA-LIC-PT",
        "Lotes que vencen pronto",
        "Busca la caja 17860000000086",
        "Movimientos de kardex de esta semana",
    ]

    def filtrar(self, a):
        if a.tiene("minimo", "reponer", "reorden", "alerta", "falta"):
            from ..services.inventario import alertas_stock
            al = alertas_stock()
            filas = [[x["producto"].nombre, f"{num(x['stock'], 1)} {x['producto'].unidad_medida}", x["texto"]] for x in al]
            return respuesta(f"{len(al)} productos en alerta de reposición." if al else "Ningún producto está en alerta.",
                             intencion="filtrar", tabla={"columnas": ["Producto", "Stock", "Alerta"], "filas": filas} if al else None)
        if a.tiene("movimiento", "kardex", "entrada", "salida", "merma"):
            from ..models import MovimientoKardex
            qs = MovimientoKardex.objects.select_related("lote__producto", "usuario")
            for k, v in {"entrada": "ENTRADA", "salida": "SALIDA", "merma": "MERMA", "consumo": "CONSUMO",
                         "ajuste": "AJUSTE", "devolucion": "DEVOLUCION", "produccion": "PRODUCCION"}.items():
                if a.tiene(k):
                    qs = qs.filter(tipo=v)
                    break
            if a.desde:
                qs = qs.filter(fecha__range=(a.desde, a.hasta))
            filas = [[fecha(m.fecha), m.get_tipo_display(), m.lote.codigo, f"{num(m.cantidad, 1)} {m.unidad}",
                      m.usuario.username] for m in qs[:MAX_FILAS]]
            return respuesta(f"{qs.count()} movimientos de kardex.", intencion="filtrar",
                             tabla={"columnas": ["Fecha", "Tipo", "Lote", "Cantidad", "Usuario"], "filas": filas})
        if a.tiene("caduc", "vence", "vencer"):
            return self.buscar_lote(a)
        qs = Existencia.objects.filter(cantidad__gt=0).select_related("lote__producto", "ubicacion")
        zona = next((z for z, _ in Zona.choices if normalizar(z) in a.texto), None)
        if zona:
            qs = qs.filter(ubicacion__zona=zona)
        for c in a.codigos:
            if c.startswith("ZONA-"):
                qs = qs.filter(ubicacion__codigo=c)
        productos = productos_mencionados(a.texto)
        if productos:
            qs = qs.filter(lote__producto__in=productos)
        filas = [[e.ubicacion.codigo, e.lote.producto.nombre, e.lote.codigo, f"{num(e.cantidad, 1)} {e.lote.unidad}",
                  e.lote.get_estado_display()] for e in qs.order_by("ubicacion__codigo")[:MAX_FILAS]]
        total = qs.count()
        return respuesta(f"{total} existencias" + (f" en {zona}" if zona else "") + ".", intencion="filtrar",
                         tabla={"columnas": ["Ubicación", "Producto", "Lote", "Cantidad", "Estado"], "filas": filas},
                         enlaces=[{"texto": "Abrir inventario", "url": url("core:inventarios", zona=zona or "")}])

    def registrar(self, a):
        if not a.tiene("conteo", "conte", "contar", "conto", "fisico"):
            return respuesta("Puedo registrar conteos físicos: «registra conteo del lote PT-ALM-2611-0005: 48 kg».",
                             intencion="registrar")
        lote = next((r["lote"] for r in (traz.resolver_codigo(c) for c in a.codigos) if r.get("lote")), None)
        if not lote:
            return respuesta("¿De qué lote es el conteo?", intencion="registrar")
        ub_cod = next((c for c in a.codigos if c.startswith("ZONA-")), None)
        exs = lote.existencias.filter(cantidad__gt=0).select_related("ubicacion")
        ub = UbicacionWMS.objects.filter(codigo=ub_cod).first() if ub_cod else (exs[0].ubicacion if exs.count() == 1 else None)
        if not ub:
            opciones = ", ".join(e.ubicacion.codigo for e in exs) or "sin existencias"
            return respuesta(f"El lote está en varias ubicaciones ({opciones}). Dime cuál contaste.", intencion="registrar")
        cantidad = a.cantidades[0][0] if a.cantidades else (a.numeros[-1] if a.numeros else None)
        if cantidad is None:
            return respuesta("¿Cuántas unidades contaste?", intencion="registrar")
        return self.proponer("conteo", {"lote": lote.pk, "ubicacion": ub.pk, "cantidad": str(cantidad)},
                             f"conteo físico de {num(cantidad, 1)} {lote.unidad} del lote {lote.codigo} en {ub.codigo}")

    def ejecutar_conteo(self, lote, ubicacion, cantidad):
        from ..services.inventario import registrar_conteo
        c = registrar_conteo(self.user, lote=Lote.objects.get(pk=lote), ubicacion=UbicacionWMS.objects.get(pk=ubicacion),
                             cantidad_fisica=Decimal(cantidad))
        texto = f"Conteo registrado. Sistema {num(c.cantidad_sistema, 1)}, físico {num(c.cantidad_fisica, 1)}."
        texto += " Coincide." if c.exacto else f" Diferencia de {num(c.diferencia, 1)}: queda pendiente de ajuste autorizado."
        r = respuesta(texto, enlaces=[{"texto": "Inventario", "url": url("core:inventarios")}])
        r["objeto"] = c
        return r

    def buscar(self, a):
        if a.codigos:
            return self.leer_codigo(a)
        if self._lotes_desde(a):
            return self.buscar_lote(a)
        return self.filtrar(a)


# =============================================================================
# 4 · DISTRIBUCIÓN
# =============================================================================
class BotDistribucion(Bot):
    modulo = Modulo.DISTRIBUCION
    titulo = "asistente de Distribución"
    ejemplos = [
        "Pedidos pendientes de despacho",
        "Despachos en tránsito del camión CBF-5678",
        "Escanea 17860000000086 en DSP-2611-0005",
        "Entrega completa de DSP-2611-0005, 12 km, costo 5",
        "Despachos al CEDI de este mes",
        "Indicadores de entregas a tiempo",
    ]
    estados = {"preparacion": "PREP", "picking": "PREP", "listo": "LISTO", "transito": "ENVIADO", "enviad": "ENVIADO",
               "despachad": "ENVIADO", "recibid": "CONFIRMADO", "entregad": "ENTREGADO", "no entregad": "NOENTREGA"}

    def filtrar(self, a):
        if a.tiene("pedido") and a.tiene("pendiente", "por despachar", "sin despachar"):
            qs = Pedido.objects.filter(estado__in=["CONF", "RESERV", "PAGADO"]).select_related("cliente", "destino")
            filas = [[p.codigo, p.cliente.nombre if p.cliente else p.nombre, p.get_estado_display(),
                      fecha(p.fecha_requerida), p.prioridad] for p in qs.order_by("prioridad", "fecha_requerida")[:MAX_FILAS]]
            return respuesta(f"{qs.count()} pedidos pendientes de despacho.", intencion="filtrar",
                             tabla={"columnas": ["Pedido", "Cliente", "Estado", "Requerido", "Prioridad"], "filas": filas})
        qs = Despacho.objects.select_related("destino", "vehiculo")
        estado = next((v for k, v in sorted(self.estados.items(), key=lambda x: -len(x[0])) if k in a.texto), None)
        if estado:
            qs = qs.filter(estado=estado)
        elif a.tiene("pendiente"):
            qs = qs.filter(estado__in=["PREP", "LISTO"])
        if a.tiene("cedi"):
            qs = qs.filter(destino__tipo="CEDI")
        for c in a.codigos:
            qs_v = qs.filter(Q(vehiculo__placa__iexact=c) | Q(placa_vehiculo__iexact=c))
            if qs_v.exists():
                qs = qs_v
        destinos = [d for d in Destino.objects.all() if coincide_nombre(a.texto, d.nombre)]
        if destinos and not a.tiene("cedi"):
            qs = qs.filter(destino__in=destinos)
        if a.desde:
            qs = qs.filter(fecha_programada__range=(a.desde, a.hasta))
        filas = [[d.codigo, str(d.destino or d.cedi_destino), d.get_estado_display(), fecha(d.fecha_programada),
                  d.vehiculo.placa if d.vehiculo else d.placa_vehiculo or "—"] for d in qs[:MAX_FILAS]]
        return respuesta(f"{qs.count()} despachos.", intencion="filtrar",
                         tabla={"columnas": ["Despacho", "Destino", "Estado", "Programado", "Vehículo"], "filas": filas},
                         enlaces=[{"texto": "Abrir distribución", "url": url("core:distribucion", estado=estado or "")}])

    def registrar(self, a):
        desp = next((r["objeto"] for r in (traz.resolver_codigo(c) for c in a.codigos) if r["tipo"] == "despacho"), None)
        if not desp:
            return respuesta("Indica el despacho, por ejemplo «escanea 17860000000086 en DSP-2611-0005».",
                             intencion="registrar")
        if a.tiene("escane", "carga", "cargar", "leer"):
            codigo = next((c for c in a.codigos if traz.resolver_codigo(c)["tipo"] in ("itf14", "empaque")), None)
            if not codigo:
                return respuesta("No veo un ITF-14 o código de caja válido para escanear.", intencion="registrar")
            return self.proponer("escaneo", {"despacho": desp.pk, "codigo": codigo},
                                 f"carga de la caja {codigo} en {desp.codigo}")
        if a.tiene("entreg", "recibid"):
            resultado = "PARCIAL" if a.tiene("parcial") else "RECHAZADO" if a.tiene("rechaz") else \
                "FALLIDO" if a.tiene("no se pudo", "fallid", "no entreg") else "COMPLETO"
            km = re.search(r"(\d+(?:\.\d+)?)\s*(?:km|kilometros)", a.texto)
            costo = re.search(r"costo\s*(?:de\s*)?\$?\s*(\d+(?:\.\d+)?)", a.texto)
            params = {"despacho": desp.pk, "resultado": resultado, "km": km.group(1) if km else None,
                      "costo": costo.group(1) if costo else None}
            resumen = f"entrega {dict(Despacho.Resultado.choices)[resultado].lower()} de {desp.codigo}" + \
                      (f", {params['km']} km" if km else "") + (f", costo $ {params['costo']}" if costo else "")
            return self.proponer("entrega", params, resumen)
        return respuesta("Para despachos puedo registrar escaneos de carga y resultados de entrega.", intencion="registrar")

    def ejecutar_escaneo(self, despacho, codigo):
        caja = traz.registrar_escaneo_carga(self.user, Despacho.objects.get(pk=despacho), codigo)
        r = respuesta(f"Caja {caja.codigo} (lote {caja.lote.codigo}, {caja.unidades} unidades) cargada.")
        r["objeto"] = caja
        return r

    def ejecutar_entrega(self, despacho, resultado, km, costo):
        from ..services.distribucion import registrar_entrega
        d = registrar_entrega(self.user, Despacho.objects.get(pk=despacho), resultado=resultado,
                              distancia_km=Decimal(km) if km else None, costo_logistico=Decimal(costo) if costo else None)
        r = respuesta(f"{d.codigo}: {d.get_estado_display()}.", enlaces=[{"texto": "Abrir despacho", "url": d.get_absolute_url()}])
        r["objeto"] = d
        return r

    def buscar(self, a):
        if a.codigos:
            return self.leer_codigo(a)
        return self.filtrar(a)


# =============================================================================
# 5 · CLIENTES, PEDIDOS Y VENTAS
# =============================================================================
class BotVentas(Bot):
    modulo = Modulo.VENTAS
    titulo = "asistente Comercial"
    ejemplos = [
        "Pedidos pendientes de Panadería El Trigal",
        "Pedidos de la tienda en línea de este mes",
        "Clientes mayoristas",
        "Historial del cliente Comedor Universitario",
        "Registra un reclamo del pedido PED-2611-0012: llegó una botella rota",
        "¿Cuánto vendimos el mes pasado?",
    ]
    estados = {"confirmad": "CONF", "reservad": "RESERV", "pagad": "PAGADO", "despachad": "DESPACH",
               "entregad": "ENTREG", "cancelad": "CANCEL"}

    def _clientes(self, a):
        return [c for c in Cliente.objects.all() if coincide_nombre(a.texto, c.nombre)]

    def filtrar(self, a):
        if a.tiene("reclamo", "devolucion", "novedad"):
            qs = Reclamo.objects.select_related("cliente", "lote")
            if a.tiene("abierto", "pendiente"):
                qs = qs.exclude(estado__in=["RESUELTO", "RECHAZADO"])
            filas = [[r.codigo, r.get_tipo_display(), r.cliente.nombre if r.cliente else "—",
                      r.lote.codigo if r.lote else "—", r.get_estado_display()] for r in qs[:MAX_FILAS]]
            return respuesta(f"{qs.count()} reclamos.", intencion="filtrar",
                             tabla={"columnas": ["Código", "Tipo", "Cliente", "Lote", "Estado"], "filas": filas})
        if a.tiene("cliente") and not a.tiene("pedido") and not self._clientes(a):
            qs = Cliente.objects.filter(activo=True)
            for k, v in {"mayorista": "MAYORISTA", "minorista": "MINORISTA", "final": "FINAL",
                         "institucional": "INSTIT"}.items():
                if a.tiene(k):
                    qs = qs.filter(tipo=v)
            filas = [[c.codigo, c.nombre, c.get_tipo_display(), c.get_canal_display(), c.ciudad] for c in qs[:MAX_FILAS]]
            return respuesta(f"{qs.count()} clientes.", intencion="filtrar",
                             tabla={"columnas": ["Código", "Nombre", "Tipo", "Canal", "Ciudad"], "filas": filas})
        qs = Pedido.objects.select_related("cliente")
        estado = self._estado(a)
        if estado:
            qs = qs.filter(estado=estado)
        elif a.tiene("pendiente"):
            qs = qs.filter(estado__in=["CONF", "RESERV", "PAGADO", "DESPACH"])
        clientes = self._clientes(a)
        if clientes:
            qs = qs.filter(cliente__in=clientes)
        for k, v in {"tienda": "WEB", "en linea": "WEB", "web": "WEB", "directa": "DIRECTO", "distribuidor": "DISTRIB",
                     "institucional": "INSTIT", "feria": "FERIA"}.items():
            if a.tiene(k):
                qs = qs.filter(canal=v)
                break
        if a.desde:
            qs = qs.filter(creado__range=(a.desde, a.hasta))
        filas = [[p.codigo, p.cliente.nombre if p.cliente else p.nombre, p.get_estado_display(), fecha(p.creado),
                  f"$ {num(p.total)}"] for p in qs[:MAX_FILAS]]
        return respuesta(f"{qs.count()} pedidos" + (f" ({a.rango_texto})" if a.rango_texto else "") + ".",
                         intencion="filtrar",
                         tabla={"columnas": ["Pedido", "Cliente", "Estado", "Fecha", "Total"], "filas": filas},
                         enlaces=[{"texto": "Abrir ventas", "url": url("core:ventas", estado=estado or "",
                                                                       cliente=clientes[0].pk if clientes else "")}])

    def buscar(self, a):
        if a.codigos:
            return self.leer_codigo(a)
        clientes = self._clientes(a)
        if clientes and a.tiene("historial", "compras", "cliente"):
            from ..services.ventas import historial_cliente
            c = clientes[0]
            h = historial_cliente(c)
            filas = [[p.codigo, fecha(p.creado), p.get_estado_display(), f"$ {num(p.total)}"] for p in h["pedidos"][:MAX_FILAS]]
            return respuesta(f"{c.nombre} ({c.get_tipo_display()}): {h['pedidos'].count()} pedidos, "
                             f"{h['pendientes'].count()} pendientes, compras facturadas $ {num(h['total_comprado'])}, "
                             f"{h['reclamos'].count()} reclamos.", intencion="buscar",
                             tabla={"columnas": ["Pedido", "Fecha", "Estado", "Total"], "filas": filas},
                             enlaces=[{"texto": "Ficha del cliente", "url": url("core:cliente_detalle", c.pk)}])
        return self.filtrar(a)

    def describir_documento(self, r):
        if r["tipo"] == "pedido":
            p = r["objeto"]
            desp = p.despachos.order_by("-fecha_programada").first()
            texto = (f"{p.codigo} de {p.cliente.nombre if p.cliente else p.nombre}: {p.get_estado_display()}, "
                     f"total $ {num(p.total)}.")
            if desp:
                texto += f" Despacho {desp.codigo}: {desp.get_estado_display()}."
            if hasattr(p, "venta"):
                texto += f" Factura {p.venta.numero}."
            return respuesta(texto, intencion="leer_codigo", enlaces=[{"texto": "Abrir pedido", "url": p.get_absolute_url()}])
        return super().describir_documento(r)

    def registrar(self, a):
        if not a.tiene("reclamo", "novedad", "devolucion"):
            return respuesta("Puedo registrar reclamos o novedades: «registra un reclamo del pedido PED-…: motivo».",
                             intencion="registrar")
        pedido = next((r["objeto"] for r in (traz.resolver_codigo(c) for c in a.codigos) if r["tipo"] == "pedido"), None)
        lote = next((r["lote"] for r in (traz.resolver_codigo(c) for c in a.codigos) if r.get("lote")), None)
        if not (pedido or lote):
            return respuesta("Indica el pedido o el lote del reclamo.", intencion="registrar")
        descripcion = a.original.split(":", 1)[1].strip() if ":" in a.original else a.original
        tipo = "NOVEDAD" if a.tiene("novedad") else "DEVOL" if a.tiene("devolucion") else "RECLAMO"
        return self.proponer("reclamo", {"pedido": pedido.pk if pedido else None, "lote": lote.pk if lote else None,
                                         "tipo": tipo, "descripcion": descripcion[:500]},
                             f"{dict(Reclamo.Tipo.choices)[tipo].lower()} "
                             f"{'del pedido ' + pedido.codigo if pedido else 'del lote ' + lote.codigo}: «{descripcion[:80]}»")

    def ejecutar_reclamo(self, pedido, lote, tipo, descripcion):
        from ..services.ventas import registrar_reclamo
        r_ = registrar_reclamo(self.user, tipo=tipo, descripcion=descripcion,
                               pedido=Pedido.objects.filter(pk=pedido).first(), lote=Lote.objects.filter(pk=lote).first())
        r = respuesta(f"Registré {r_.codigo}. Queda abierto para análisis.")
        r["objeto"] = r_
        return r


# =============================================================================
# 6 · TALENTO HUMANO
# =============================================================================
class BotTalento(Bot):
    modulo = Modulo.TALENTO
    titulo = "asistente de Talento humano"
    escribe = False
    ejemplos = [
        "Usuarios con rol operario",
        "¿Quién trabaja en la estación de destilación?",
        "Intentos denegados de esta semana",
        "Actividad del usuario op.almacen hoy",
        "¿Quién registró el lote PT-ALM-2611-0005?",
        "Indicadores de actividad del mes",
    ]

    def filtrar(self, a):
        User = get_user_model()
        if a.tiene("denegad", "bloquead", "actividad", "accion", "sobrescritura", "fallid", "hizo", "bitacora"):
            qs = RegistroAuditoria.objects.all()
            if a.tiene("denegad", "bloquead"):
                qs = qs.filter(accion="DENEGADO")
            if a.tiene("sobrescritura"):
                qs = qs.filter(sobrescritura_admin=True)
            if a.tiene("fallid"):
                qs = qs.filter(accion="LOGIN_KO")
            usuarios = [u for u in User.objects.all() if normalizar(u.username) in a.texto]
            if usuarios:
                qs = qs.filter(usuario__in=usuarios)
            if a.desde:
                qs = qs.filter(timestamp__range=(a.desde, a.hasta))
            filas = [[fecha(r.timestamp), r.username, r.get_accion_display(), r.objeto_repr or r.detalle[:60]]
                     for r in qs[:MAX_FILAS]]
            return respuesta(f"{qs.count()} eventos en la bitácora.", intencion="filtrar",
                             tabla={"columnas": ["Fecha", "Usuario", "Acción", "Objeto / detalle"], "filas": filas})
        qs = User.objects.select_related("perfil").order_by("username")
        for k, v in {"operari": Rol.OPERARIO, "compras": Rol.COMPRAS, "comercial": Rol.COMERCIAL, "logistic": Rol.LOGISTICA,
                     "contad": Rol.CONTADOR, "administrador": Rol.ADMIN, "cliente": Rol.CLIENTE}.items():
            if a.tiene(k):
                qs = qs.filter(perfil__rol=v)
                break
        for k, v in {"recepcion": "RECEPCION", "almidon": "ALMIDONES", "fermentacion": "FERMENTACION",
                     "destilacion": "DESTILACION", "envasado": "ENVASADO", "almacen": "ALMACEN"}.items():
            if a.tiene(k):
                qs = qs.filter(perfil__estacion=v)
                break
        if a.tiene("inactiv", "desactivad"):
            qs = qs.filter(Q(is_active=False) | Q(perfil__estacion_activa=False))
        filas = [[u.username, u.get_full_name(), u.perfil.get_rol_display(), u.perfil.get_estacion_display() or "—",
                  "Sí" if u.is_active and u.perfil.estacion_activa else "No"] for u in qs[:MAX_FILAS * 2]]
        return respuesta(f"{qs.count()} usuarios.", intencion="filtrar",
                         tabla={"columnas": ["Usuario", "Nombre", "Rol", "Estación", "Activo"], "filas": filas},
                         enlaces=[{"texto": "Gestionar usuarios", "url": url("core:usuarios")}])

    def buscar_lote(self, a):
        """Responsabilidad: quién registró y modificó un lote y sus movimientos."""
        lotes = self._lotes_desde(a)
        if len(lotes) != 1:
            return super().buscar_lote(a)
        lote = lotes[0]
        eventos = RegistroAuditoria.objects.filter(
            Q(modelo="Lote", objeto_id=str(lote.pk)) | Q(objeto_repr__contains=lote.codigo)).order_by("timestamp")
        filas = [[fecha(e.timestamp), e.username, e.get_accion_display(), e.detalle[:70]] for e in eventos[:MAX_FILAS * 2]]
        creador = lote.creado_por.username
        return respuesta(f"El lote {lote.codigo} lo creó {creador}"
                         + (f" y lo liberó {lote.liberado_por.username}" if lote.liberado_por else "")
                         + f". {eventos.count()} eventos registrados.", intencion="buscar_lote",
                         tabla={"columnas": ["Fecha", "Usuario", "Acción", "Detalle"], "filas": filas})

    def buscar(self, a):
        if a.codigos:
            return self.buscar_lote(a)
        return self.filtrar(a)


# =============================================================================
# 7 · CONTABILIDAD
# =============================================================================
class BotContabilidad(Bot):
    modulo = Modulo.CONTABILIDAD
    titulo = "asistente de Contabilidad"
    escribe = False
    ejemplos = [
        "Asientos de ventas de este mes",
        "Saldo de la cuenta 1.1.03.04",
        "¿El inventario concilia con contabilidad?",
        "Asientos del lote PT-ALM-2611-0005",
        "Asientos de costo logístico del mes pasado",
        "Margen bruto y resultado del periodo",
    ]
    origenes = {"venta": "VENTA", "compra": "COMPRA", "consumo": "CONSUMO", "produccion": "PRODUCC", "merma": "MERMA",
                "ajuste": "AJUSTE", "cedi": "CEDI", "costo de venta": "COSTOVTA", "devolucion": "DEVOL",
                "logistic": "LOGIST", "manual": "MANUAL"}

    def filtrar(self, a):
        from ..services.contabilidad import conciliacion_inventario, libro_mayor
        if a.tiene("concilia", "cuadra el inventario"):
            c = conciliacion_inventario()
            filas = [[f["cuenta"], f["nombre"], f"$ {num(f['contable'])}", f"$ {num(f['inventario'])}",
                      f"$ {num(f['diferencia'])}"] for f in c["filas"]]
            return respuesta("El inventario concilia con contabilidad." if c["concilia"] else
                             "Hay diferencias entre inventario y contabilidad.", intencion="filtrar",
                             tabla={"columnas": ["Cuenta", "Nombre", "Contable", "Inventario", "Diferencia"], "filas": filas})
        cuenta = next((c for c in a.codigos if CuentaContable.objects.filter(codigo=c).exists()), None)
        if not cuenta:
            m = re.search(r"\b(\d(?:\.\d{1,2}){1,3})\b", a.texto)
            cuenta = m.group(1) if m and CuentaContable.objects.filter(codigo=m.group(1)).exists() else None
        if cuenta and a.tiene("saldo", "mayor", "cuenta"):
            lm = libro_mayor(cuenta, a.desde, a.hasta)
            filas = [[fecha(f["fecha"]), f["asiento"], f["descripcion"][:50], num(f["debe"]), num(f["haber"]), num(f["saldo"])]
                     for f in lm["filas"][-MAX_FILAS:]]
            return respuesta(f"Saldo de {lm['cuenta']}: $ {num(lm['saldo'])}.", intencion="filtrar",
                             tabla={"columnas": ["Fecha", "Asiento", "Descripción", "Debe", "Haber", "Saldo"], "filas": filas})
        qs = AsientoContable.objects.filter(anulado=False)
        origen = next((v for k, v in self.origenes.items() if k in a.texto), None)
        if origen:
            qs = qs.filter(origen=origen)
        if a.desde:
            qs = qs.filter(fecha__range=(a.desde, a.hasta))
        filas = [[x.numero, fecha(x.fecha), x.get_origen_display(), x.descripcion[:60], f"$ {num(x.total_debe)}"]
                 for x in qs[:MAX_FILAS]]
        return respuesta(f"{qs.count()} asientos.", intencion="filtrar",
                         tabla={"columnas": ["Asiento", "Fecha", "Origen", "Descripción", "Valor"], "filas": filas},
                         enlaces=[{"texto": "Libro diario", "url": url("core:contabilidad", origen=origen or "")}])

    def buscar_lote(self, a):
        lotes = self._lotes_desde(a)
        if len(lotes) != 1:
            return super().buscar_lote(a)
        lote = lotes[0]
        asientos = AsientoContable.objects.filter(movimiento__lote=lote).order_by("fecha")
        filas = [[x.numero, fecha(x.fecha), x.get_origen_display(), f"$ {num(x.total_debe)}"] for x in asientos]
        valor = (lote.stock_actual * lote.costo_unitario) if lote.costo_unitario is not None else None
        return respuesta(f"Lote {lote.codigo}: costo unitario $ {num(lote.costo_unitario, 4)}, valor en stock "
                         f"$ {num(valor)}. {asientos.count()} asientos vinculados.", intencion="buscar_lote",
                         tabla={"columnas": ["Asiento", "Fecha", "Origen", "Valor"], "filas": filas})

    def buscar(self, a):
        if a.codigos and not all(CuentaContable.objects.filter(codigo=c).exists() for c in a.codigos):
            return self.buscar_lote(a)
        if a.tiene("margen", "resultado", "utilidad"):
            return self.kpis(a)
        return self.filtrar(a)


# =============================================================================
# CLIENTES (tienda y trazabilidad pública)
# =============================================================================
class BotCliente(Bot):
    modulo = None
    titulo = "asistente de la tienda BAKELY"
    escribe = False
    ejemplos = [
        "¿Qué almidones tienen?",
        "Licores de menos de 15 dólares",
        "¿El almidón de yuca tiene gluten?",
        "Rastrea mi botella AGU-2608-00007",
        "Estado de mi pedido PED-2611-0003 con mi correo cliente@ejemplo.ec",
        "¿Cuánto tarda el envío?",
    ]

    def responder(self, texto, conversacion):
        a = analizar(texto)
        if a.intencion == "ayuda":
            return self.ayuda()
        if a.codigos:
            return self.codigo(a)
        if a.tiene("envio", "entrega", "tarda", "demora"):
            return respuesta("Las entregas en Tulcán suelen salir al día siguiente del pedido; fuera de la ciudad, "
                             "coordinamos la fecha al confirmar. Puedes consultar el estado con el código de tu pedido y "
                             "tu correo.", intencion="envio")
        return self.catalogo(a)

    def catalogo(self, a):
        qs = Producto.objects.filter(publicado_tienda=True, activo=True)
        if a.tiene("almidon"):
            qs = qs.filter(linea="ALMIDON")
        if a.tiene("licor", "bebida", "aguardiente", "cerveza", "alcohol"):
            qs = qs.filter(linea="BEBIDA")
        m = re.search(r"(menos de|hasta|maximo)\s*\$?\s*(\d+(?:\.\d+)?)", a.texto)
        if m:
            qs = qs.filter(precio_venta__lte=Decimal(m.group(2)))
        especificos = [] if a.tiene("que tienen", "cuales", "menos de", "hasta") else productos_mencionados(a.texto, qs)
        if len(especificos) == 1:
            p = especificos[0]
            disp = "disponible" if p.stock_disponible() > 0 else "bajo pedido"
            extra = ""
            if a.tiene("gluten", "alergen", "alergia"):
                extra = f" Alérgenos y avisos: {p.alergenos or 'sin alérgenos declarados'}."
            return respuesta(f"{p.nombre}: $ {num(p.precio_venta)} ({p.presentacion}), {disp}. {p.descripcion_corta}{extra}",
                             intencion="catalogo", enlaces=[{"texto": "Ver producto", "url": p.get_absolute_url()}])
        filas = [[p.nombre, f"$ {num(p.precio_venta)}", p.presentacion,
                  "Disponible" if p.stock_disponible() > 0 else "Bajo pedido"] for p in qs]
        if not filas:
            return respuesta("No encontré productos con esa descripción.", intencion="catalogo")
        aviso = " Las bebidas alcohólicas se venden solo a mayores de 18 años." if qs.filter(linea="BEBIDA").exists() else ""
        return respuesta(f"Tenemos {len(filas)} productos.{aviso}", intencion="catalogo",
                         tabla={"columnas": ["Producto", "Precio", "Presentación", "Disponibilidad"], "filas": filas},
                         enlaces=[{"texto": "Ir a la tienda", "url": url("core:catalogo")}])

    def codigo(self, a):
        r = traz.resolver_codigo(a.codigos[0])
        if r["tipo"] == "pedido":
            return self._pedido(r["objeto"], a)
        lote = r.get("lote")
        if r["tipo"] == "itf14":
            return respuesta(f"Ese ITF-14 corresponde a {r['objeto'].descripcion} de {r['objeto'].producto.nombre}. "
                             f"Para ver el lote, escanea el QR de la caja o de la botella.", intencion="trazabilidad")
        if not lote or lote.tipo != "PT":
            return respuesta(r.get("error") or "No encontré ese código. Revisa el código impreso junto al QR.",
                             intencion="trazabilidad")
        etapas = [f"{e.etapa} ({e.fecha:%d/%m/%Y})" for e in (lote.orden.registros.order_by("fecha") if lote.orden else [])]
        texto = (f"{lote.producto.nombre}, lote {lote.codigo}, elaborado el {fecha(lote.fecha_elaboracion)}"
                 + (f", consumir antes del {fecha(lote.fecha_caducidad)}" if lote.fecha_caducidad else "") + ". "
                 + ("Control de metanol conforme. " if lote.pcc1_conforme else "")
                 + (f"Certificado de inocuidad {lote.certificado_inocuidad}. " if lote.certificado_inocuidad else "")
                 + (("Proceso: " + ", ".join(etapas) + ".") if etapas else ""))
        return respuesta(texto, voz=texto.split(". ")[0], intencion="trazabilidad",
                         enlaces=[{"texto": "Ver trazabilidad", "url": url("core:trazabilidad_detalle", lote.qr_token)}])

    def _pedido(self, pedido, a):
        correo = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", a.original)
        propio = (self.user is not None and self.user.is_authenticated and pedido.usuario_web_id == self.user.pk) or \
                 (correo and correo.group(0).lower() == (pedido.email or "").lower())
        if not propio:
            return respuesta("Para proteger tus datos, escribe el código del pedido junto con el correo con el que "
                             "compraste.", intencion="pedido")
        desp = pedido.despachos.order_by("-fecha_programada").first()
        texto = f"Tu pedido {pedido.codigo} está {pedido.get_estado_display().lower()}."
        if desp and desp.fecha_entrega_real:
            texto += f" Se entregó el {fecha(desp.fecha_entrega_real)}."
        elif desp:
            texto += f" Salida programada para el {fecha(desp.fecha_programada)}."
        return respuesta(texto, intencion="pedido")


BOTS = {
    "ABAST": BotAbastecimiento, "PROD": BotProduccion, "INV": BotInventarios, "DIST": BotDistribucion,
    "VENTAS": BotVentas, "RRHH": BotTalento, "CONTA": BotContabilidad, "CLIENTE": BotCliente,
}
