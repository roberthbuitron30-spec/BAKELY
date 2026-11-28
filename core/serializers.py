"""Serializadores DRF por módulo + entradas de los servicios + vistas públicas de trazabilidad."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from .models import (
    AsientoContable, Categoria, Cliente, ConteoCiclico, CorteDestilacion, CuentaContable, DetalleOrdenCompra,
    DetallePedido, Despacho, DetalleDespacho, Destino, EmpaqueLogistico, Equipo, Existencia, LecturaIoT, LineaAsiento,
    Lote, MovimientoKardex, OrdenCompra, OrdenProduccion, Pedido, PresentacionLogistica, Producto, Proveedor,
    RecepcionCompra, Reclamo, RegistroAuditoria, RegistroEtapa, Ruta, UbicacionWMS, UnidadSerializada, Vehiculo, Venta,
)


def _ms(modelo, campos="__all__", solo_lectura=(), extra=None):
    """Fábrica de ModelSerializer simples (evita repetir clases de una línea)."""
    meta = type("Meta", (), {"model": modelo, "fields": campos, "read_only_fields": list(solo_lectura)})
    return type(f"{modelo.__name__}Serializer", (serializers.ModelSerializer,), {"Meta": meta, **(extra or {})})


# ------------------------------------------------------------------ Catálogo / público
class CategoriaSerializer(serializers.ModelSerializer):
    class Meta:
        model = Categoria
        fields = ["id", "nombre", "slug", "tipo", "linea", "icono"]


class ProductoPublicoSerializer(serializers.ModelSerializer):
    categoria = CategoriaSerializer(read_only=True)
    imagen_url = serializers.SerializerMethodField()
    disponible = serializers.SerializerMethodField()

    class Meta:
        model = Producto
        fields = ["codigo", "nombre", "categoria", "linea", "imagen_url", "imagen_alt", "descripcion_corta",
                  "descripcion_tecnica", "flujo_operativo", "presentacion", "contenido_neto", "unidad_medida",
                  "graduacion_abv", "alergenos", "notas_sensoriales", "usos_recomendados", "precio_venta",
                  "requiere_mayoria_edad", "gtin13", "disponible"]

    def get_imagen_url(self, obj):
        if not obj.imagen:
            return None
        req = self.context.get("request")
        return req.build_absolute_uri(obj.imagen.url) if req else obj.imagen.url

    def get_disponible(self, obj):
        return obj.stock_disponible() > 0


class TrazabilidadPublicaSerializer(serializers.Serializer):
    """Lo que ve un consumidor: sin costos, usuarios ni clientes."""

    def to_representation(self, lote: Lote):
        p = lote.producto
        origenes = [{"materia_prima": o.producto.nombre, "lote": o.codigo, "procedencia": o.origen_geografico or None,
                     "productor": (o.proveedor_ref.nombre if o.proveedor_ref else o.proveedor) or None,
                     "recibido": o.fecha_elaboracion.isoformat()}
                    for o in lote.lotes_origen.select_related("producto", "proveedor_ref") if o.tipo == "MP"]
        hitos = [{"etapa": r.etapa, "fecha": r.fecha.isoformat(), "control": r.control, "conforme": r.conforme}
                 for r in (lote.orden.registros.order_by("fecha") if lote.orden else lote.registros.order_by("fecha"))]
        return {"producto": p.nombre, "sku": p.codigo, "gtin13": p.gtin13, "lote": lote.codigo,
                "estado": lote.get_estado_display(), "elaborado": lote.fecha_elaboracion.isoformat(),
                "caduca": lote.fecha_caducidad.isoformat() if lote.fecha_caducidad else None,
                "abv": float(lote.abv_final) if lote.abv_final is not None else None,
                "humedad_pct": float(lote.humedad_final_pct) if lote.humedad_final_pct is not None else None,
                "pcc1_conforme": lote.pcc1_conforme, "certificado_inocuidad": lote.certificado_inocuidad or None,
                "origen": origenes, "proceso": hitos}


# ------------------------------------------------------------------ Maestros e inventario
ProductoSerializer = _ms(Producto, solo_lectura=("costo_promedio", "gtin13"))
ProveedorSerializer = _ms(Proveedor)
ClienteSerializer = _ms(Cliente)
DestinoSerializer = _ms(Destino)
VehiculoSerializer = _ms(Vehiculo)
CuentaSerializer = _ms(CuentaContable)
UbicacionSerializer = _ms(UbicacionWMS, solo_lectura=("codigo",))
PresentacionSerializer = _ms(PresentacionLogistica)
EmpaqueSerializer = _ms(EmpaqueLogistico, solo_lectura=("qr_token", "creado_por", "escaneado_en_carga"),
                        extra={"itf14": serializers.CharField(read_only=True)})
UnidadSerializadaSerializer = _ms(UnidadSerializada, solo_lectura=("qr_token", "envasado_por"))
RegistroAuditoriaSerializer = _ms(RegistroAuditoria)
ConteoSerializer = _ms(ConteoCiclico, solo_lectura=("cantidad_sistema", "usuario", "ajustado"),
                       extra={"diferencia": serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True),
                              "exacto": serializers.BooleanField(read_only=True)})


class ExistenciaSerializer(serializers.ModelSerializer):
    lote_codigo = serializers.CharField(source="lote.codigo", read_only=True)
    producto = serializers.CharField(source="lote.producto.codigo", read_only=True)
    ubicacion_codigo = serializers.CharField(source="ubicacion.codigo", read_only=True)
    caducidad = serializers.DateField(source="lote.fecha_caducidad", read_only=True)
    estado_lote = serializers.CharField(source="lote.estado", read_only=True)

    class Meta:
        model = Existencia
        fields = ["id", "lote", "lote_codigo", "producto", "ubicacion", "ubicacion_codigo", "cantidad", "caducidad",
                  "estado_lote"]


class MovimientoKardexSerializer(serializers.ModelSerializer):
    usuario = serializers.StringRelatedField(read_only=True)
    valor = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = MovimientoKardex
        fields = "__all__"


class MovimientoCrearSerializer(serializers.Serializer):
    """Movimientos manuales vía API: transferencias, mermas y ajustes autorizados."""
    tipo = serializers.ChoiceField(choices=[("TRANSF", "Transferencia"), ("MERMA", "Merma"), ("AJUSTE", "Ajuste")])
    lote = serializers.PrimaryKeyRelatedField(queryset=Lote.objects.all())
    cantidad = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal("0.001"))
    ubicacion_origen = serializers.PrimaryKeyRelatedField(queryset=UbicacionWMS.objects.all(), required=False, allow_null=True)
    ubicacion_destino = serializers.PrimaryKeyRelatedField(queryset=UbicacionWMS.objects.all(), required=False, allow_null=True)
    motivo_merma = serializers.ChoiceField(choices=MovimientoKardex.MotivoMerma.choices, required=False, allow_blank=True)
    referencia = serializers.CharField(required=False, allow_blank=True, max_length=80)


# ------------------------------------------------------------------ Abastecimiento
class DetalleOCSerializer(serializers.ModelSerializer):
    pendiente = serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True)
    producto_codigo = serializers.CharField(source="producto.codigo", read_only=True)

    class Meta:
        model = DetalleOrdenCompra
        fields = ["id", "producto", "producto_codigo", "cantidad", "costo_unitario", "cantidad_recibida", "pendiente"]
        read_only_fields = ["cantidad_recibida"]


class OrdenCompraSerializer(serializers.ModelSerializer):
    detalles = DetalleOCSerializer(many=True, read_only=True)
    total = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    proveedor_nombre = serializers.CharField(source="proveedor.nombre", read_only=True)

    class Meta:
        model = OrdenCompra
        fields = "__all__"
        read_only_fields = ["codigo", "estado", "creada_por", "aprobada_por", "fecha_aprobacion", "fecha_cierre"]


class OrdenCompraCrearSerializer(serializers.Serializer):
    proveedor = serializers.PrimaryKeyRelatedField(queryset=Proveedor.objects.filter(activo=True))
    fecha_entrega_prometida = serializers.DateField()
    origen = serializers.CharField(required=False, allow_blank=True)
    lineas = serializers.ListField(child=serializers.DictField(), min_length=1,
                                   help_text='[{"producto": 1, "cantidad": "100", "costo_unitario": "0.35"}]')


class RecepcionCrearSerializer(serializers.Serializer):
    linea = serializers.PrimaryKeyRelatedField(queryset=DetalleOrdenCompra.objects.all())
    cantidad_recibida = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal("0.001"))
    cantidad_rechazada = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal("0"), default=0)
    ubicacion = serializers.PrimaryKeyRelatedField(queryset=UbicacionWMS.objects.filter(activa=True))
    inspeccion = serializers.DictField(required=False, default=dict)


RecepcionSerializer = _ms(RecepcionCompra)


# ------------------------------------------------------------------ Producción
class EquipoSerializer(serializers.ModelSerializer):
    porcentaje_llenado = serializers.IntegerField(read_only=True)
    ultimas = serializers.SerializerMethodField()

    class Meta:
        model = Equipo
        fields = "__all__"

    def get_ultimas(self, obj):
        out = {}
        for var in obj.limites.keys():
            l = obj.ultima_lectura(var)
            if l:
                out[var] = {"valor": float(l.valor), "ts": l.timestamp.isoformat(), "alerta": l.fuera_de_rango,
                            "origen": l.origen}
        return out


class OrdenProduccionSerializer(serializers.ModelSerializer):
    producto_nombre = serializers.CharField(source="producto.nombre", read_only=True)
    cantidad_ejecutada = serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True)
    cumplimiento_pct = serializers.DecimalField(max_digits=7, decimal_places=1, read_only=True)
    balance = serializers.SerializerMethodField()

    class Meta:
        model = OrdenProduccion
        fields = "__all__"
        read_only_fields = ["codigo", "creada_por", "linea", "unidad"]

    def get_balance(self, obj):
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in obj.balance_materia().items()}


class LoteSerializer(serializers.ModelSerializer):
    stock_actual = serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True)
    producto_codigo = serializers.CharField(source="producto.codigo", read_only=True)

    class Meta:
        model = Lote
        fields = "__all__"
        read_only_fields = ["estado", "liberado_por", "fecha_liberacion", "qr_token", "creado_por", "pcc1_conforme",
                            "costo_unitario"]


class CorteDestilacionSerializer(serializers.ModelSerializer):
    lap_carga = serializers.DecimalField(max_digits=10, decimal_places=3, read_only=True)
    lap_corazon = serializers.DecimalField(max_digits=10, decimal_places=3, read_only=True)

    class Meta:
        model = CorteDestilacion
        exclude = ["registro"]
        read_only_fields = ["conforme", "motivos_no_conformidad"]


class RegistroEtapaSerializer(serializers.ModelSerializer):
    corte = CorteDestilacionSerializer(required=False)
    registrado_por = serializers.StringRelatedField(read_only=True)

    class Meta:
        model = RegistroEtapa
        fields = "__all__"
        read_only_fields = ["conforme", "desviaciones", "registrado_por", "firmado", "aprobado_por", "fecha_aprobacion"]


class LecturaManualSerializer(serializers.Serializer):
    equipo = serializers.SlugRelatedField(slug_field="codigo", queryset=Equipo.objects.all())
    variable = serializers.CharField(max_length=20)
    valor = serializers.DecimalField(max_digits=10, decimal_places=4)


class LecturaIoTEntradaSerializer(serializers.Serializer):
    dispositivo = serializers.CharField(max_length=40)
    variable = serializers.CharField(max_length=20)
    valor = serializers.DecimalField(max_digits=10, decimal_places=4)
    ts = serializers.DateTimeField(required=False)
    equipo = serializers.CharField(required=False, max_length=20)

    def validate_ts(self, value):
        if value and value > timezone.now() + timedelta(minutes=5):
            raise serializers.ValidationError("Marca de tiempo en el futuro (revise el reloj del ESP32).")
        return value


class LecturaIoTSerializer(serializers.ModelSerializer):
    equipo = serializers.CharField(source="equipo.codigo")

    class Meta:
        model = LecturaIoT
        fields = ["id", "equipo", "variable", "valor", "timestamp", "fuera_de_rango", "dispositivo", "origen"]


# ------------------------------------------------------------------ Ventas
class DetallePedidoSerializer(serializers.ModelSerializer):
    producto_codigo = serializers.CharField(source="producto.codigo", read_only=True)

    class Meta:
        model = DetallePedido
        fields = ["id", "producto", "producto_codigo", "cantidad", "precio_unitario", "cantidad_despachada"]


class PedidoSerializer(serializers.ModelSerializer):
    detalles = DetallePedidoSerializer(many=True, read_only=True)
    cliente_nombre = serializers.CharField(source="cliente.nombre", read_only=True, default=None)

    class Meta:
        model = Pedido
        exclude = ["usuario_web"]
        read_only_fields = ["codigo", "estado", "total", "vendedor", "fecha_entrega"]


class PedidoCrearSerializer(serializers.Serializer):
    cliente = serializers.PrimaryKeyRelatedField(queryset=Cliente.objects.filter(activo=True))
    destino = serializers.PrimaryKeyRelatedField(queryset=Destino.objects.all(), required=False, allow_null=True)
    fecha_requerida = serializers.DateField(required=False, allow_null=True)
    prioridad = serializers.IntegerField(min_value=1, max_value=3, default=2)
    lineas = serializers.ListField(child=serializers.DictField(), min_length=1,
                                   help_text='[{"producto": "PT-ALM-PAP-01", "cantidad": 50}]')


VentaSerializer = _ms(Venta)
ReclamoSerializer = _ms(Reclamo, solo_lectura=("codigo", "registrado_por", "estado", "fecha_cierre"))


# ------------------------------------------------------------------ Distribución
class DetalleDespachoSerializer(serializers.ModelSerializer):
    lote_codigo = serializers.CharField(source="lote.codigo", read_only=True)

    class Meta:
        model = DetalleDespacho
        exclude = ["despacho"]


class DespachoSerializer(serializers.ModelSerializer):
    detalles = DetalleDespachoSerializer(many=True, read_only=True)
    a_tiempo = serializers.BooleanField(read_only=True, allow_null=True)

    class Meta:
        model = Despacho
        fields = "__all__"
        read_only_fields = ["codigo", "estado", "fecha_envio", "creado_por", "payload_enviado", "respuesta_cedi",
                            "fecha_entrega_real", "resultado_entrega"]


RutaSerializer = _ms(Ruta, solo_lectura=("codigo", "responsable"),
                     extra={"distancia_km": serializers.DecimalField(max_digits=10, decimal_places=1, read_only=True)})


class ConfirmacionCediSerializer(serializers.Serializer):
    codigo_despacho = serializers.CharField()
    recibido_en = serializers.DateTimeField()
    diferencias = serializers.ListField(child=serializers.DictField(), required=False)
    recibido_por = serializers.CharField(required=False)


# ------------------------------------------------------------------ Contabilidad
class LineaAsientoSerializer(serializers.ModelSerializer):
    cuenta = serializers.CharField(source="cuenta.codigo")
    cuenta_nombre = serializers.CharField(source="cuenta.nombre")

    class Meta:
        model = LineaAsiento
        fields = ["cuenta", "cuenta_nombre", "debe", "haber", "detalle"]


class AsientoSerializer(serializers.ModelSerializer):
    lineas = LineaAsientoSerializer(many=True, read_only=True)

    class Meta:
        model = AsientoContable
        fields = "__all__"


# ------------------------------------------------------------------ Chat
class MensajeAsistenteSerializer(serializers.Serializer):
    texto = serializers.CharField(max_length=1000, allow_blank=True)
    canal = serializers.ChoiceField(choices=[("TEXTO", "Texto"), ("VOZ", "Voz")], default="TEXTO")
