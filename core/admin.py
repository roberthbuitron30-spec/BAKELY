"""
Administración de maestros (proveedores, clientes, vehículos, cuentas, productos, recetas…).
Los documentos operativos (Kardex, asientos, bitácora) son de solo lectura aquí: se crean desde los servicios.
"""
from django.contrib import admin
from django.utils.html import format_html

from .models import (
    AsientoContable, Categoria, Cliente, ConteoCiclico, ConversacionChat, CorteDestilacion, CuentaContable, Despacho,
    DetalleDespacho, DetalleOrdenCompra, DetallePedido, Destino, EmpaqueLogistico, Equipo, Existencia, LecturaIoT,
    LineaAsiento, Lote, MovimientoKardex, OrdenCompra, OrdenProduccion, Pedido, PerfilUsuario, PermisoModulo,
    PresentacionLogistica, Producto, Proveedor, RecepcionCompra, RecetaInsumo, Reclamo, RegistroAuditoria,
    RegistroEtapa, Ruta, UbicacionWMS, UnidadSerializada, Vehiculo, Venta,
)


class SoloLectura(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class RecetaInline(admin.TabularInline):
    model = RecetaInsumo
    fk_name = "producto"
    extra = 0


class PresentacionInline(admin.TabularInline):
    model = PresentacionLogistica
    extra = 0
    readonly_fields = ("gtin14",)


@admin.register(Producto)
class ProductoAdmin(admin.ModelAdmin):
    list_display = ("miniatura", "codigo", "nombre", "categoria", "linea", "regla_rotacion", "precio_venta", "gtin13",
                    "publicado_tienda")
    list_filter = ("linea", "categoria", "publicado_tienda")
    search_fields = ("codigo", "nombre", "gtin13")
    readonly_fields = ("costo_promedio",)
    inlines = [RecetaInline, PresentacionInline]

    @admin.display(description="Foto")
    def miniatura(self, obj):
        return format_html('<img src="{}" style="height:36px;border-radius:6px">', obj.imagen.url) if obj.imagen else "—"


@admin.register(Proveedor)
class ProveedorAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "tipo", "ciudad", "lead_time_acordado_dias", "activo")
    list_filter = ("tipo", "activo")
    search_fields = ("codigo", "nombre", "ruc")
    filter_horizontal = ("insumos",)


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "tipo", "canal", "ciudad", "activo")
    list_filter = ("tipo", "canal")
    search_fields = ("codigo", "nombre", "identificacion", "email")


@admin.register(Destino)
class DestinoAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "tipo", "ciudad", "distancia_planta_km")
    list_filter = ("tipo",)


@admin.register(Vehiculo)
class VehiculoAdmin(admin.ModelAdmin):
    list_display = ("placa", "descripcion", "capacidad_kg", "propio", "transportista", "activo")


@admin.register(CuentaContable)
class CuentaAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "tipo", "acepta_movimiento", "activa")
    list_filter = ("tipo",)


class DetalleOCInline(admin.TabularInline):
    model = DetalleOrdenCompra
    extra = 0
    readonly_fields = ("cantidad_recibida",)


@admin.register(OrdenCompra)
class OrdenCompraAdmin(admin.ModelAdmin):
    list_display = ("codigo", "proveedor", "estado", "fecha_emision", "fecha_entrega_prometida")
    list_filter = ("estado", "proveedor__tipo")
    readonly_fields = ("codigo", "estado", "aprobada_por", "fecha_aprobacion", "fecha_cierre")
    inlines = [DetalleOCInline]


class CorteInline(admin.StackedInline):
    model = CorteDestilacion
    extra = 0
    readonly_fields = ("conforme", "motivos_no_conformidad")


@admin.register(RegistroEtapa)
class RegistroEtapaAdmin(SoloLectura):
    list_display = ("orden", "etapa", "estacion", "control", "conforme", "registrado_por", "fecha")
    list_filter = ("estacion", "control", "conforme")
    inlines = [CorteInline]


@admin.register(Lote)
class LoteAdmin(admin.ModelAdmin):
    list_display = ("codigo", "producto", "tipo", "estado", "fecha_elaboracion", "fecha_caducidad", "costo_unitario")
    list_filter = ("estado", "tipo", "producto__linea")
    search_fields = ("codigo",)
    filter_horizontal = ("lotes_origen",)
    readonly_fields = ("qr_token", "estado", "liberado_por", "fecha_liberacion", "costo_unitario")


@admin.register(Equipo)
class EquipoAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "tipo", "estacion", "estado", "dispositivo_iot", "sensor_verificado")
    list_filter = ("tipo", "estacion", "sensor_verificado")


class DetalleDespachoInline(admin.TabularInline):
    model = DetalleDespacho
    extra = 0


@admin.register(Despacho)
class DespachoAdmin(admin.ModelAdmin):
    list_display = ("codigo", "destino", "estado", "fecha_programada", "vehiculo", "resultado_entrega")
    list_filter = ("estado",)
    readonly_fields = ("codigo", "estado", "payload_enviado", "respuesta_cedi", "fecha_envio")
    inlines = [DetalleDespachoInline]


class LineaInline(admin.TabularInline):
    model = LineaAsiento
    extra = 0
    can_delete = False

    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(AsientoContable)
class AsientoAdmin(SoloLectura):
    list_display = ("numero", "fecha", "origen", "descripcion")
    list_filter = ("origen",)
    inlines = [LineaInline]


@admin.register(RegistroAuditoria)
class AuditoriaAdmin(SoloLectura):
    list_display = ("timestamp", "username", "rol", "modulo", "accion", "objeto_repr", "sobrescritura_admin", "ip")
    list_filter = ("accion", "rol", "modulo", "sobrescritura_admin")
    search_fields = ("username", "objeto_repr", "detalle")


@admin.register(MovimientoKardex)
class KardexAdmin(SoloLectura):
    list_display = ("fecha", "tipo", "lote", "cantidad", "unidad", "costo_unitario", "saldo_lote", "usuario")
    list_filter = ("tipo", "estacion")


@admin.register(LecturaIoT)
class LecturaAdmin(SoloLectura):
    list_display = ("timestamp", "equipo", "variable", "valor", "origen", "fuera_de_rango")
    list_filter = ("equipo", "variable", "origen", "fuera_de_rango")


class PermisoInline(admin.TabularInline):
    model = PermisoModulo
    extra = 0
    fk_name = "perfil"


@admin.register(PerfilUsuario)
class PerfilAdmin(admin.ModelAdmin):
    list_display = ("usuario", "rol", "estacion", "estacion_activa", "cargo")
    list_filter = ("rol", "estacion")
    inlines = [PermisoInline]


for m in (Categoria, UbicacionWMS, OrdenProduccion, UnidadSerializada, Existencia, ConteoCiclico, Pedido, DetallePedido,
          Ruta, Venta, Reclamo, RecepcionCompra, EmpaqueLogistico, PresentacionLogistica, ConversacionChat):
    admin.site.register(m)
