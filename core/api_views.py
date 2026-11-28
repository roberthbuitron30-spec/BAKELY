"""
BAKELY · API REST

  Público ........ /api/catalogo/  /api/trazabilidad/<uuid>/  /api/trazabilidad/buscar/?codigo=
  Por módulo ..... /api/abastecimiento/…  /api/produccion/…  /api/inventarios/…  /api/distribucion/…
                   /api/ventas/…  /api/talento/…  /api/contabilidad/…
  Transversal .... /api/codigos/?codigo=   /api/trazabilidad/interna/?codigo=   /api/analitica/<modulo>/
  Asistentes ..... /api/asistente/<modulo>/  (texto o transcripción de voz)
  Integraciones .. /api/iot/lecturas/ (X-Device-Key)  /api/cedi/confirmacion/ (Bearer)

Toda escritura pasa por core/services (mismas reglas, permisos y auditoría que las pantallas).
Autenticación: sesión o token (POST /api/token/).
"""
import hmac
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied as DjPermissionDenied
from django.core.exceptions import ValidationError as DjValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from . import chat
from . import serializers as S
from .models import (
    AsientoContable, Cliente, ConteoCiclico, CuentaContable, Despacho, Destino, EmpaqueLogistico, Equipo, Estacion,
    Existencia, LecturaIoT, Lote, Modulo, MovimientoKardex, Nivel, OrdenCompra, OrdenProduccion, Pedido, Producto,
    Proveedor, Reclamo, RegistroAuditoria, RegistroEtapa, Ruta, UbicacionWMS, UnidadSerializada, Vehiculo, Venta,
)
from .permissions import EsPersonalPlanta, LecturaTodosEdicionPorEstacion, PermisoModuloDRF, puede
from .services import abastecimiento as abast
from .services import analitica, contabilidad as conta, distribucion as dist, inventario as inv
from .services import produccion as prod, trazabilidad as traz, ventas as vtas
from .services.auditoria import auditar, diff_campos, snapshot
from .services.iot import procesar_lectura_iot


def _dj(exc):
    if isinstance(exc, DjPermissionDenied):
        return PermissionDenied(str(exc))
    if isinstance(exc, DjValidationError):
        return ValidationError(exc.messages)
    return exc


def servicio(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (DjPermissionDenied, DjValidationError) as e:
        raise _dj(e)


class Base(viewsets.GenericViewSet):
    """Permiso por módulo + auditoría de altas/ediciones hechas directamente por la API."""
    permission_classes = [PermisoModuloDRF]
    modulo = None

    def perform_create(self, serializer):
        obj = serializer.save(**self.extra_create_kwargs())
        auditar(self.request.user, "CREAR", obj, detalle="API", modulo=self.modulo)

    def perform_update(self, serializer):
        antes = snapshot(serializer.instance)
        obj = serializer.save()
        auditar(self.request.user, "EDITAR", obj, cambios=diff_campos(antes, snapshot(obj)), detalle="API",
                modulo=self.modulo)

    def extra_create_kwargs(self):
        return {}


class Lectura(mixins.ListModelMixin, mixins.RetrieveModelMixin, Base):
    pass


class Maestro(mixins.CreateModelMixin, mixins.UpdateModelMixin, Lectura):
    nivel_escritura = {"create": Nivel.AUTORIZAR, "update": Nivel.AUTORIZAR, "partial_update": Nivel.AUTORIZAR}


# =============================================================================
# PÚBLICO
# =============================================================================
class CatalogoPublicoViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = S.ProductoPublicoSerializer
    permission_classes = [permissions.AllowAny]
    throttle_classes = [AnonRateThrottle]
    lookup_field = "codigo"

    def get_queryset(self):
        qs = Producto.objects.filter(publicado_tienda=True, activo=True).select_related("categoria")
        linea = self.request.query_params.get("linea")
        return qs.filter(linea=linea) if linea else qs


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def trazabilidad_publica(request, token):
    r = traz.resolver_codigo(str(token))
    lote = r.get("lote")
    if not lote or lote.tipo != "PT":
        return Response({"detail": "Código no registrado."}, status=404)
    data = S.TrazabilidadPublicaSerializer(lote).data
    if r["tipo"] == "unidad":
        u = r["objeto"]
        data["unidad"] = {"serial": u.serial, "sello_fiscal": u.sello_fiscal or None, "envasado": u.fecha_envasado.isoformat(),
                          "caja": u.empaque.codigo if u.empaque else None}
    if r["tipo"] == "empaque":
        data["caja"] = {"codigo": r["objeto"].codigo, "itf14": r["objeto"].itf14, "unidades": r["objeto"].unidades}
    return Response(data)


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@throttle_classes([AnonRateThrottle])
def trazabilidad_publica_buscar(request):
    r = traz.resolver_codigo(request.query_params.get("codigo", ""))
    lote = r.get("lote")
    if r["tipo"] == "itf14":
        return Response({"tipo": "itf14", "gtin14": r["objeto"].gtin14, "producto": r["objeto"].producto.nombre,
                         "presentacion": r["objeto"].descripcion})
    if not lote or lote.tipo != "PT":
        return Response({"detail": r.get("error") or "Código no registrado."}, status=404)
    return Response(S.TrazabilidadPublicaSerializer(lote).data)


# =============================================================================
# 1 · ABASTECIMIENTO
# =============================================================================
class ProveedorViewSet(Maestro):
    modulo = Modulo.ABASTECIMIENTO
    queryset = Proveedor.objects.all()
    serializer_class = S.ProveedorSerializer

    @action(detail=True)
    def indicadores(self, request, pk=None):
        fila = next((x for x in analitica.abastecimiento()["por_proveedor"] if x["proveedor"].pk == int(pk)), None)
        return Response({k: v for k, v in (fila or {}).items() if k != "proveedor"})


class OrdenCompraViewSet(Lectura):
    modulo = Modulo.ABASTECIMIENTO
    serializer_class = S.OrdenCompraSerializer
    nivel_escritura = {"create": Nivel.CREAR, "aprobar": Nivel.AUTORIZAR, "recibir": Nivel.VER}

    def get_queryset(self):
        qs = OrdenCompra.objects.select_related("proveedor").prefetch_related("detalles__producto")
        p = self.request.query_params
        if p.get("estado"):
            qs = qs.filter(estado=p["estado"])
        if p.get("proveedor"):
            qs = qs.filter(proveedor_id=p["proveedor"])
        if p.get("desde"):
            qs = qs.filter(fecha_emision__gte=p["desde"])
        return qs

    def create(self, request):
        s = S.OrdenCompraCrearSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        lineas = [(get_object_or_404(Producto, pk=l["producto"]), Decimal(str(l["cantidad"])),
                   Decimal(str(l["costo_unitario"]))) for l in d["lineas"]]
        oc = servicio(abast.crear_orden_compra, request.user, proveedor=d["proveedor"], lineas=lineas,
                      fecha_entrega_prometida=d["fecha_entrega_prometida"], origen=d.get("origen", ""))
        return Response(S.OrdenCompraSerializer(oc).data, status=201)

    @action(detail=True, methods=["post"])
    def aprobar(self, request, pk=None):
        return Response(S.OrdenCompraSerializer(servicio(abast.aprobar_orden_compra, request.user, self.get_object())).data)

    @action(detail=True, methods=["post"])
    def recibir(self, request, pk=None):
        s = S.RecepcionCrearSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if d["linea"].orden_id != int(pk):
            raise ValidationError("La línea no pertenece a esta orden de compra.")
        rec = servicio(abast.recibir_linea, request.user, d["linea"], cantidad_recibida=d["cantidad_recibida"],
                       cantidad_rechazada=d["cantidad_rechazada"], ubicacion=d["ubicacion"], inspeccion=d["inspeccion"])
        return Response(S.RecepcionSerializer(rec).data, status=201)


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def necesidades_compra(request):
    if not puede(request.user, Modulo.ABASTECIMIENTO):
        raise PermissionDenied()
    return Response([{"producto": n["producto"].codigo, "nombre": n["producto"].nombre, "comprar": n["comprar"],
                      "stock": n["stock"], "en_camino": n["en_camino"], "motivos": n["motivos"],
                      "proveedores": [p.codigo for p in n["proveedores"]]} for n in abast.necesidades_de_compra()])


# =============================================================================
# 2 · PRODUCCIÓN
# =============================================================================
class OrdenProduccionViewSet(Lectura, mixins.CreateModelMixin):
    modulo = Modulo.PRODUCCION
    serializer_class = S.OrdenProduccionSerializer
    nivel_escritura = {"create": Nivel.AUTORIZAR}

    def get_queryset(self):
        qs = OrdenProduccion.objects.select_related("producto", "equipo")
        for campo in ("estado", "linea"):
            if self.request.query_params.get(campo):
                qs = qs.filter(**{campo: self.request.query_params[campo]})
        return qs

    def create(self, request):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        op = servicio(prod.crear_orden, request.user, producto=d["producto"], cantidad_planificada=d["cantidad_planificada"],
                      fecha_planificada=d.get("fecha_planificada"), equipo=d.get("equipo"), responsable=d.get("responsable"))
        return Response(self.get_serializer(op).data, status=201)


class EquipoViewSet(Lectura):
    modulo = Modulo.PRODUCCION
    queryset = Equipo.objects.all()
    serializer_class = S.EquipoSerializer
    lookup_field = "codigo"

    @action(detail=True)
    def serie(self, request, codigo=None):
        eq = self.get_object()
        horas = int(request.query_params.get("horas", 12))
        qs = eq.lecturas.filter(variable=request.query_params.get("variable", "TEMP"),
                                timestamp__gte=timezone.now() - timedelta(hours=horas)).order_by("timestamp")
        return Response(S.LecturaIoTSerializer(qs[:2000], many=True).data)


class RegistroEtapaViewSet(Lectura, mixins.CreateModelMixin):
    """eBR: solo inserción (integridad tipo 21 CFR Part 11)."""
    modulo = Modulo.PRODUCCION
    queryset = RegistroEtapa.objects.select_related("orden", "registrado_por").prefetch_related("corte")
    serializer_class = S.RegistroEtapaSerializer

    def create(self, request):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = dict(s.validated_data)
        reg = servicio(prod.registrar_etapa, request.user, d.pop("orden"), estacion=d.pop("estacion"), etapa=d.pop("etapa"),
                       control=d.pop("control", "GEN"), variables=d.pop("variables", {}), equipo=d.pop("equipo", None),
                       lote=d.pop("lote", None), cantidad_entrada=d.pop("cantidad_entrada", None),
                       cantidad_salida=d.pop("cantidad_salida", None), merma=d.pop("merma", None),
                       observaciones=d.pop("observaciones", ""), corte=d.pop("corte", None), origen_detalle="API")
        return Response(self.get_serializer(reg).data, status=201)


class LoteViewSet(Lectura):
    modulo = Modulo.PRODUCCION
    serializer_class = S.LoteSerializer
    lookup_field = "codigo"
    nivel_escritura = {"liberar": Nivel.AUTORIZAR}

    def get_queryset(self):
        qs = Lote.objects.select_related("producto")
        p = self.request.query_params
        for campo in ("estado", "tipo"):
            if p.get(campo):
                qs = qs.filter(**{campo: p[campo]})
        if p.get("sku"):
            qs = qs.filter(producto__codigo=p["sku"])
        if p.get("q"):
            qs = qs.filter(Q(codigo__icontains=p["q"]) | Q(producto__nombre__icontains=p["q"]))
        return qs

    @action(detail=True, methods=["post"])
    def liberar(self, request, codigo=None):
        lote = servicio(prod.liberar_lote, request.user, self.get_object(), forzar=bool(request.data.get("forzar")),
                        motivo=request.data.get("motivo", ""))
        return Response(S.LoteSerializer(lote).data)

    @action(detail=True)
    def trazabilidad(self, request, codigo=None):
        return Response(_traza_json(self.get_object()))


@api_view(["POST"])
@permission_classes([EsPersonalPlanta])
def lectura_manual(request):
    """Lectura tomada por un operario. Queda con origen MANUAL."""
    s = S.LecturaManualSerializer(data=request.data)
    s.is_valid(raise_exception=True)
    l = servicio(prod.registrar_lectura_manual, request.user, **s.validated_data)
    return Response(S.LecturaIoTSerializer(l).data, status=201)


# =============================================================================
# 3 · INVENTARIOS
# =============================================================================
class ProductoViewSet(Maestro):
    modulo = Modulo.INVENTARIOS
    queryset = Producto.objects.select_related("categoria")
    serializer_class = S.ProductoSerializer
    lookup_field = "codigo"

    @action(detail=True)
    def reposicion(self, request, codigo=None):
        p = self.get_object()
        r = analitica.punto_reorden(p)
        return Response({"stock": p.stock_total(), "disponible": p.stock_disponible(), "reservado": p.stock_reservado(),
                         **{k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items()}})


class UbicacionViewSet(Lectura):
    modulo = Modulo.INVENTARIOS
    queryset = UbicacionWMS.objects.all()
    serializer_class = S.UbicacionSerializer


class ExistenciaViewSet(Lectura):
    modulo = Modulo.INVENTARIOS
    serializer_class = S.ExistenciaSerializer

    def get_queryset(self):
        qs = Existencia.objects.filter(cantidad__gt=0).select_related("lote__producto", "ubicacion")
        p = self.request.query_params
        if p.get("zona"):
            qs = qs.filter(ubicacion__zona=p["zona"])
        if p.get("sku"):
            qs = qs.filter(lote__producto__codigo=p["sku"])
        if p.get("estado"):
            qs = qs.filter(lote__estado=p["estado"])
        return qs


class KardexViewSet(Lectura, mixins.CreateModelMixin):
    """El Kardex es inmutable. Por API solo se crean transferencias, mermas y ajustes autorizados."""
    modulo = Modulo.INVENTARIOS
    serializer_class = S.MovimientoKardexSerializer

    def get_queryset(self):
        qs = MovimientoKardex.objects.select_related("lote", "usuario")
        p = self.request.query_params
        if p.get("tipo"):
            qs = qs.filter(tipo=p["tipo"])
        if p.get("lote"):
            qs = qs.filter(lote__codigo=p["lote"])
        if p.get("desde"):
            qs = qs.filter(fecha__date__gte=p["desde"])
        return qs

    def create(self, request):
        s = S.MovimientoCrearSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = dict(s.validated_data)
        if d["tipo"] == "AJUSTE":
            d["autorizado_por"] = request.user
        mov = servicio(inv.registrar_movimiento, user=request.user, **d)
        return Response(S.MovimientoKardexSerializer(mov).data, status=201)


class ConteoViewSet(Lectura, mixins.CreateModelMixin):
    modulo = Modulo.INVENTARIOS
    queryset = ConteoCiclico.objects.select_related("lote", "ubicacion")
    serializer_class = S.ConteoSerializer
    nivel_escritura = {"create": Nivel.CREAR, "ajustar": Nivel.AUTORIZAR}

    def create(self, request):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        c = servicio(inv.registrar_conteo, request.user, lote=d["lote"], ubicacion=d["ubicacion"],
                     cantidad_fisica=d["cantidad_fisica"])
        return Response(self.get_serializer(c).data, status=201)

    @action(detail=True, methods=["post"])
    def ajustar(self, request, pk=None):
        mov = servicio(inv.ajustar_por_conteo, request.user, self.get_object())
        return Response({"ajustado": True, "movimiento": mov.pk if mov else None})


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def alertas_stock(request):
    if not puede(request.user, Modulo.INVENTARIOS):
        raise PermissionDenied()
    return Response([{"producto": a["producto"].codigo, "stock": a["stock"], "nivel": a["nivel"], "umbral": a["umbral"],
                      "texto": a["texto"]} for a in inv.alertas_stock()])


# =============================================================================
# 4 · DISTRIBUCIÓN
# =============================================================================
class VehiculoViewSet(Maestro):
    modulo = Modulo.DISTRIBUCION
    queryset = Vehiculo.objects.all()
    serializer_class = S.VehiculoSerializer


class DestinoViewSet(Maestro):
    modulo = Modulo.DISTRIBUCION
    queryset = Destino.objects.select_related("cliente")
    serializer_class = S.DestinoSerializer


class DespachoViewSet(Lectura):
    modulo = Modulo.DISTRIBUCION
    serializer_class = S.DespachoSerializer
    nivel_escritura = {"confirmar": Nivel.MODIFICAR, "entrega": Nivel.MODIFICAR, "escanear": Nivel.MODIFICAR,
                       "pick": Nivel.MODIFICAR}

    def get_queryset(self):
        qs = Despacho.objects.prefetch_related("detalles__lote", "pedidos").select_related("destino", "vehiculo")
        p = self.request.query_params
        if p.get("estado"):
            qs = qs.filter(estado=p["estado"])
        if p.get("destino"):
            qs = qs.filter(destino__codigo=p["destino"])
        return qs

    @action(detail=True)
    def contrato(self, request, pk=None):
        """JSON `despacho_planta_hacia_cedi`."""
        d = self.get_object()
        return Response(d.payload_enviado or dist.construir_contrato_cedi(d))

    @action(detail=True, methods=["post"])
    def pick(self, request, pk=None):
        d = self.get_object()
        if not LecturaTodosEdicionPorEstacion().has_object_permission(request, self, d):
            raise PermissionDenied("Solo Almacén/Logística hacen picking.")
        n = d.detalles.update(pickeado=True) if request.data.get("todo") else \
            d.detalles.filter(pk=request.data.get("detalle")).update(pickeado=True)
        return Response({"marcadas": n})

    @action(detail=True, methods=["post"])
    def escanear(self, request, pk=None):
        caja = servicio(traz.registrar_escaneo_carga, request.user, self.get_object(), request.data.get("codigo", ""))
        return Response(S.EmpaqueSerializer(caja).data)

    @action(detail=True, methods=["post"])
    def confirmar(self, request, pk=None):
        d = servicio(dist.confirmar_despacho, request.user, self.get_object(), enviar_api=request.data.get("enviar_api", True))
        return Response({"estado": d.estado, "contrato": d.payload_enviado, "respuesta_cedi": d.respuesta_cedi})

    @action(detail=True, methods=["post"])
    def entrega(self, request, pk=None):
        f = request.data
        d = servicio(dist.registrar_entrega, request.user, self.get_object(), resultado=f.get("resultado", "COMPLETO"),
                     recibido_por=f.get("recibido_por", ""),
                     costo_logistico=Decimal(str(f["costo_logistico"])) if f.get("costo_logistico") is not None else None,
                     distancia_km=Decimal(str(f["distancia_km"])) if f.get("distancia_km") is not None else None)
        return Response(S.DespachoSerializer(d).data)


class RutaViewSet(Lectura):
    modulo = Modulo.DISTRIBUCION
    queryset = Ruta.objects.select_related("vehiculo")
    serializer_class = S.RutaSerializer

    @action(detail=True)
    def paradas(self, request, pk=None):
        r = self.get_object()
        return Response([{"orden": d.orden_en_ruta, "despacho": d.codigo, "destino": str(d.destino),
                          "estado": d.estado, "prioridad": d.prioridad} for d in r.despachos.order_by("orden_en_ruta")])


# =============================================================================
# 5 · CLIENTES Y VENTAS
# =============================================================================
class ClienteViewSet(Maestro):
    modulo = Modulo.VENTAS
    queryset = Cliente.objects.all()
    serializer_class = S.ClienteSerializer
    nivel_escritura = {"create": Nivel.CREAR, "update": Nivel.MODIFICAR, "partial_update": Nivel.MODIFICAR}

    @action(detail=True)
    def historial(self, request, pk=None):
        h = vtas.historial_cliente(self.get_object())
        return Response({"pedidos": S.PedidoSerializer(h["pedidos"][:50], many=True).data,
                         "total_comprado": h["total_comprado"], "reclamos": h["reclamos"].count()})


class PedidoViewSet(Lectura):
    modulo = Modulo.VENTAS
    serializer_class = S.PedidoSerializer
    nivel_escritura = {"create": Nivel.CREAR, "reservar": Nivel.MODIFICAR, "cancelar": Nivel.MODIFICAR,
                       "facturar": Nivel.AUTORIZAR}

    def get_queryset(self):
        qs = Pedido.objects.prefetch_related("detalles__producto").select_related("cliente")
        p = self.request.query_params
        for campo in ("estado", "canal"):
            if p.get(campo):
                qs = qs.filter(**{campo: p[campo]})
        if p.get("cliente"):
            qs = qs.filter(cliente_id=p["cliente"])
        return qs

    def create(self, request):
        s = S.PedidoCrearSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        lineas = [(get_object_or_404(Producto, codigo=l["producto"]), int(l["cantidad"])) for l in d["lineas"]]
        p = servicio(vtas.crear_pedido, request.user, cliente=d["cliente"], lineas=lineas, destino=d.get("destino"),
                     fecha_requerida=d.get("fecha_requerida"), prioridad=d["prioridad"])
        return Response(S.PedidoSerializer(p).data, status=201)

    @action(detail=True, methods=["post"])
    def reservar(self, request, pk=None):
        return Response(S.PedidoSerializer(servicio(vtas.reservar_pedido, request.user, self.get_object())).data)

    @action(detail=True, methods=["post"])
    def cancelar(self, request, pk=None):
        servicio(vtas.cancelar_pedido, request.user, self.get_object(), request.data.get("motivo", ""))
        return Response({"estado": "CANCEL"})

    @action(detail=True, methods=["post"])
    def facturar(self, request, pk=None):
        return Response(S.VentaSerializer(servicio(vtas.facturar_pedido, request.user, self.get_object())).data, status=201)


class VentaViewSet(Lectura):
    modulo = Modulo.VENTAS
    queryset = Venta.objects.select_related("cliente")
    serializer_class = S.VentaSerializer


class ReclamoViewSet(Lectura, mixins.CreateModelMixin):
    modulo = Modulo.VENTAS
    queryset = Reclamo.objects.select_related("cliente", "lote")
    serializer_class = S.ReclamoSerializer

    def create(self, request):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        r = servicio(vtas.registrar_reclamo, request.user, **s.validated_data)
        return Response(self.get_serializer(r).data, status=201)


# =============================================================================
# 6 · TALENTO HUMANO · 7 · CONTABILIDAD
# =============================================================================
class AuditoriaViewSet(Lectura):
    modulo = Modulo.TALENTO
    serializer_class = S.RegistroAuditoriaSerializer

    def get_queryset(self):
        qs = RegistroAuditoria.objects.all()
        p = self.request.query_params
        for campo in ("accion", "username", "modulo"):
            if p.get(campo):
                qs = qs.filter(**{campo: p[campo]})
        return qs


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def usuarios_api(request):
    if not puede(request.user, Modulo.TALENTO):
        raise PermissionDenied()
    from .permissions import mapa_modulos
    return Response([{"username": u.username, "nombre": u.get_full_name(), "rol": u.perfil.rol,
                      "estacion": u.perfil.estacion, "activo": u.is_active and u.perfil.estacion_activa,
                      "niveles": mapa_modulos(u)}
                     for u in get_user_model().objects.select_related("perfil").prefetch_related("perfil__permisos")])


class CuentaViewSet(Lectura):
    modulo = Modulo.CONTABILIDAD
    queryset = CuentaContable.objects.all()
    serializer_class = S.CuentaSerializer
    lookup_field = "codigo"
    lookup_value_regex = r"[\d.]+"

    @action(detail=True)
    def mayor(self, request, codigo=None):
        m = conta.libro_mayor(codigo)
        return Response({"cuenta": codigo, "saldo": m["saldo"], "movimientos": m["filas"][-200:]})


class AsientoViewSet(Lectura):
    modulo = Modulo.CONTABILIDAD
    serializer_class = S.AsientoSerializer

    def get_queryset(self):
        qs = AsientoContable.objects.prefetch_related("lineas__cuenta")
        p = self.request.query_params
        if p.get("origen"):
            qs = qs.filter(origen=p["origen"])
        if p.get("desde"):
            qs = qs.filter(fecha__date__gte=p["desde"])
        if p.get("lote"):
            qs = qs.filter(movimiento__lote__codigo=p["lote"])
        return qs


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def reportes_contables(request):
    if not puede(request.user, Modulo.CONTABILIDAD):
        raise PermissionDenied()
    return Response({"balance": conta.balance_comprobacion(), "resultados": conta.estado_resultados(),
                     "conciliacion": conta.conciliacion_inventario()})


# =============================================================================
# TRANSVERSAL: códigos, trazabilidad, analítica, asistentes
# =============================================================================
def _traza_json(lote):
    a, f = traz.trazabilidad_atras(lote), traz.trazabilidad_adelante(lote)

    def atras(n):
        return {"lote": n["lote"].codigo, "producto": n["producto"].nombre,
                "proveedor": n["proveedor"].nombre if n.get("proveedor") else n.get("proveedor_texto") or None,
                "recepcion": n["recepcion"].codigo if n.get("recepcion") else None,
                "orden_compra": n["orden_compra"].codigo if n.get("orden_compra") else None,
                "orden_produccion": n["orden"].codigo if n.get("orden") else None,
                "pcc": [{"control": r.control, "etapa": r.etapa, "conforme": r.conforme, "responsable": r.registrado_por.username}
                        for r in n.get("pcc", [])],
                "balance": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in (n.get("balance") or {}).items()},
                "insumos": [atras(i) for i in n.get("insumos", []) if not i.get("ciclo")]}

    return {"atras": atras(a), "adelante": {
        "movimientos": [{"fecha": m.fecha.isoformat(), "tipo": m.tipo, "cantidad": m.cantidad,
                         "documento": (m.despacho.codigo if m.despacho else m.pedido.codigo if m.pedido else m.referencia)}
                        for m in f["movimientos"]],
        "existencias": [{"ubicacion": e.ubicacion.codigo, "cantidad": e.cantidad} for e in f["existencias"]],
        "cajas": [{"codigo": c.codigo, "itf14": c.itf14, "estado": c.estado,
                   "despacho": c.despacho.codigo if c.despacho else None} for c in f["cajas"]],
        "unidades": f["unidades"], "despachos": [d.codigo for d in f["despachos"]], "destinos": f["destinos"],
        "pedidos": [p.codigo for p in f["pedidos"]], "clientes": [c.nombre for c in f["clientes"]],
        "reclamos": [r.codigo for r in f["reclamos"]], "lotes_derivados": [l.codigo for l in f["derivados"]]}}


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def resolver_codigo(request):
    """Identifica cualquier código: QR (token o URL), ITF-14, GTIN-13, serial, caja, lote o documento."""
    r = traz.resolver_codigo(request.query_params.get("codigo", ""))
    obj = r["objeto"]
    return Response({"tipo": r["tipo"], "codigo": r["codigo"], "error": r.get("error"),
                     "objeto": str(obj) if obj else None, "lote": r["lote"].codigo if r.get("lote") else None,
                     "url": obj.get_absolute_url() if obj is not None and hasattr(obj, "get_absolute_url") else None})


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def trazabilidad_interna(request):
    if not puede(request.user, Modulo.TRAZABILIDAD):
        raise PermissionDenied()
    r = traz.resolver_codigo(request.query_params.get("codigo", ""))
    if r["tipo"] == "itf14":
        lotes = Lote.objects.filter(empaques__presentacion=r["objeto"]).distinct()
        return Response({"tipo": "itf14", "gtin14": r["objeto"].gtin14, "lotes": [l.codigo for l in lotes]})
    if not r.get("lote"):
        return Response({"detail": r.get("error") or "Código sin lote asociado."}, status=404)
    return Response({"tipo": r["tipo"], **_traza_json(r["lote"])})


@api_view(["GET"])
@permission_classes([EsPersonalPlanta])
def analitica_api(request, modulo=None):
    def limpio(i):
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in i.items()}
    modulos = [modulo.upper()] if modulo else list(analitica.PANELES)
    out = {}
    for m in modulos:
        if m not in analitica.PANELES:
            return Response({"detail": "Módulo desconocido."}, status=404)
        if puede(request.user, m):
            out[m] = [limpio(i) for i in analitica.resumen_kpis(m)]
    if not out:
        raise PermissionDenied()
    return Response(out)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@throttle_classes([UserRateThrottle, AnonRateThrottle])
def asistente(request, modulo):
    """Asistente escrito o por voz (texto transcrito). Para CLIENTE no requiere sesión."""
    s = S.MensajeAsistenteSerializer(data=request.data)
    s.is_valid(raise_exception=True)
    if not request.session.session_key:
        request.session.save()
    try:
        r = chat.procesar_mensaje(modulo.upper(), s.validated_data["texto"], request.user, request.session.session_key,
                                  canal=s.validated_data["canal"])
    except DjPermissionDenied as e:
        raise PermissionDenied(str(e))
    return Response(r)


# =============================================================================
# INTEGRACIONES (heredadas de v1)
# =============================================================================
class DispositivoIoTPermiso(permissions.BasePermission):
    def has_permission(self, request, view):
        clave = request.headers.get("X-Device-Key", "")
        esperado = settings.BAKELY.get("IOT_DEVICE_KEY", "")
        return bool(esperado) and hmac.compare_digest(clave, esperado)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([DispositivoIoTPermiso])
def iot_lecturas(request):
    """ESP32 / Node-RED. Lecturas guardadas con origen DISPOSITIVO."""
    datos = request.data if isinstance(request.data, list) else [request.data]
    if len(datos) > 500:
        raise ValidationError("Máximo 500 lecturas por petición.")
    s = S.LecturaIoTEntradaSerializer(data=datos, many=True)
    s.is_valid(raise_exception=True)
    guardadas, errores = [], []
    for i, d in enumerate(s.validated_data):
        try:
            l = procesar_lectura_iot(dispositivo=d["dispositivo"], variable=d["variable"], valor=d["valor"],
                                     timestamp=d.get("ts"), equipo_codigo=d.get("equipo"))
            guardadas.append({"id": l.id, "equipo": l.equipo.codigo, "alerta": l.fuera_de_rango})
        except DjValidationError as e:
            errores.append({"indice": i, "error": e.messages})
    return Response({"guardadas": guardadas, "errores": errores}, status=201 if guardadas else 400)


class TokenCediPermiso(permissions.BasePermission):
    def has_permission(self, request, view):
        esperado = settings.BAKELY.get("CEDI_API_TOKEN", "")
        return bool(esperado) and hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {esperado}")


@api_view(["POST"])
@authentication_classes([])
@permission_classes([TokenCediPermiso])
def cedi_confirmacion(request):
    s = S.ConfirmacionCediSerializer(data=request.data)
    s.is_valid(raise_exception=True)
    d = get_object_or_404(Despacho, codigo=s.validated_data["codigo_despacho"])
    d.estado = Despacho.Estado.CONFIRMADO
    d.fecha_entrega_real = d.fecha_entrega_real or s.validated_data["recibido_en"]
    d.resultado_entrega = d.resultado_entrega or ("PARCIAL" if s.validated_data.get("diferencias") else "COMPLETO")
    d.respuesta_cedi = {**(d.respuesta_cedi or {}), "confirmacion": request.data}
    d.save(update_fields=["estado", "fecha_entrega_real", "resultado_entrega", "respuesta_cedi"])
    auditar(None, "API", d, detalle=f"Confirmación CEDI · diferencias={len(s.validated_data.get('diferencias', []))}",
            modulo=Modulo.DISTRIBUCION)
    return Response({"ok": True, "despacho": d.codigo, "estado": d.estado})
