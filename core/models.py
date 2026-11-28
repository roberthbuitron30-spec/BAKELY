"""
BAKELY · ERP modular de la Planta de Almidones y Licores — UPEC

Esquema relacional por módulo:
  0. Base y seguridad ........ Estacion, Rol, Modulo, PerfilUsuario, PermisoModulo, Categoria, Producto
  1. Abastecimiento .......... Proveedor, OrdenCompra, DetalleOrdenCompra, RecepcionCompra
  2. Producción y PCC ........ Equipo, RecetaInsumo, OrdenProduccion, Lote, RegistroEtapa,
                                CorteDestilacion, LecturaIoT, UnidadSerializada
  3. Inventarios ............. UbicacionWMS, Existencia, MovimientoKardex, ConteoCiclico, Reserva
  4. Distribución y rutas .... Vehiculo, Destino, Ruta, Despacho, DetalleDespacho
  5. Clientes y ventas ....... Cliente, Pedido, DetallePedido, Venta, Reclamo
  6. Talento humano .......... (PerfilUsuario, PermisoModulo) + RegistroAuditoria
  7. Contabilidad ............ CuentaContable, AsientoContable, LineaAsiento
  T. Trazabilidad QR/ITF-14 .. PresentacionLogistica (GTIN-14), EmpaqueLogistico (caja física)
  A. Asistentes .............. ConversacionChat, MensajeChat

Reglas de integridad que viven en la base de datos (CheckConstraint / UniqueConstraint / índices)
y reglas de negocio que viven en core/services (origen obligatorio de cada movimiento, cuadre de
asientos, permisos). Los modelos no escriben inventario ni contabilidad por sí mismos.
"""
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q, Sum
from django.urls import reverse
from django.utils import timezone

CERO = Decimal("0")
USER = settings.AUTH_USER_MODEL


# =============================================================================
# 0. BASE Y SEGURIDAD
# =============================================================================
class Estacion(models.TextChoices):
    """Estaciones de planta. Un operario solo edita los datos de la suya."""
    RECEPCION = "RECEPCION", "Recepción, Lavado y Molienda"
    ALMIDONES = "ALMIDONES", "Almidones (Extracción y Secado)"
    FERMENTACION = "FERMENTACION", "Fermentación (IoT / Tanques)"
    DESTILACION = "DESTILACION", "Destilación y Licores (PCC-1)"
    ENVASADO = "ENVASADO", "Envasado y Etiquetado"
    ALMACEN = "ALMACEN", "Almacén WMS y Despacho"


class Rol(models.TextChoices):
    CLIENTE = "CLIENTE", "Cliente / Consumidor"
    OPERARIO = "OPERARIO", "Operario de Planta"
    COMPRAS = "COMPRAS", "Responsable de Abastecimiento"
    COMERCIAL = "COMERCIAL", "Ejecutivo Comercial"
    LOGISTICA = "LOGISTICA", "Responsable de Distribución"
    CONTADOR = "CONTADOR", "Contabilidad"
    ADMIN = "ADMIN", "Administrador General"


class Modulo(models.TextChoices):
    ABASTECIMIENTO = "ABAST", "1 · Abastecimiento y proveedores"
    PRODUCCION = "PROD", "2 · Producción y control del proceso"
    INVENTARIOS = "INV", "3 · Gestión de inventarios"
    DISTRIBUCION = "DIST", "4 · Distribución y rutas"
    VENTAS = "VENTAS", "5 · Clientes, pedidos y ventas"
    TALENTO = "RRHH", "6 · Talento humano, usuarios y permisos"
    CONTABILIDAD = "CONTA", "7 · Contabilidad"
    TRAZABILIDAD = "TRAZA", "Trazabilidad QR / ITF-14"


class Nivel(models.IntegerChoices):
    """Niveles acumulativos: quien autoriza también modifica, crea y consulta."""
    NINGUNO = 0, "Sin acceso"
    VER = 1, "Consultar"
    CREAR = 2, "Crear"
    MODIFICAR = 3, "Modificar"
    AUTORIZAR = 4, "Autorizar"


class Linea(models.TextChoices):
    ALMIDON = "ALMIDON", "Línea A · Almidones"
    BEBIDA = "BEBIDA", "Línea B · Licores y Bebidas"
    COMUN = "COMUN", "Común / Ambas líneas"


class PerfilUsuario(models.Model):
    usuario = models.OneToOneField(USER, on_delete=models.CASCADE, related_name="perfil")
    rol = models.CharField(max_length=10, choices=Rol.choices, default=Rol.CLIENTE)
    estacion = models.CharField(max_length=15, choices=Estacion.choices, blank=True,
                                help_text="Estación asignada. Solo aplica a operarios.")
    estacion_activa = models.BooleanField(default=True,
                                          help_text="Si está desactivada, el usuario queda en solo lectura.")
    codigo_empleado = models.CharField(max_length=20, blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    cedula = models.CharField("Cédula", max_length=13, blank=True)
    ultimo_cambio_clave = models.DateTimeField(null=True, blank=True)
    cargo = models.CharField(max_length=80, blank=True)
    area = models.CharField(max_length=80, blank=True)
    fecha_ingreso = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = "Perfil de usuario"
        verbose_name_plural = "Perfiles de usuario"

    def __str__(self):
        return f"{self.usuario.get_full_name() or self.usuario.username} · {self.get_rol_display()}"

    @property
    def es_admin(self):
        return self.rol == Rol.ADMIN or self.usuario.is_superuser

    @property
    def es_operario(self):
        return self.rol == Rol.OPERARIO

    def clean(self):
        if self.rol == Rol.OPERARIO and not self.estacion:
            raise ValidationError({"estacion": "Un operario debe tener una estación asignada."})


class PermisoModulo(models.Model):
    """Excepción a la matriz por rol: fija el nivel de un usuario en un módulo."""
    perfil = models.ForeignKey(PerfilUsuario, on_delete=models.CASCADE, related_name="permisos")
    modulo = models.CharField(max_length=6, choices=Modulo.choices)
    nivel = models.PositiveSmallIntegerField(choices=Nivel.choices)
    otorgado_por = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    otorgado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Permiso por módulo"
        verbose_name_plural = "Permisos por módulo"
        constraints = [models.UniqueConstraint(fields=["perfil", "modulo"], name="permiso_modulo_unico")]

    def __str__(self):
        return f"{self.perfil.usuario.username} · {self.modulo} · {self.get_nivel_display()}"


class Categoria(models.Model):
    class Tipo(models.TextChoices):
        MATERIA_PRIMA = "MP", "Materia prima"
        INSUMO = "INS", "Insumo"
        EMPAQUE = "EMP", "Material de empaque"
        PRODUCTO_TERMINADO = "PT", "Producto terminado"
        INTERMEDIO = "INT", "Producto en proceso"

    nombre = models.CharField(max_length=80)
    slug = models.SlugField(unique=True)
    tipo = models.CharField(max_length=3, choices=Tipo.choices)
    linea = models.CharField(max_length=10, choices=Linea.choices, default=Linea.COMUN)
    descripcion = models.TextField(blank=True)
    icono = models.CharField(max_length=40, default="box", help_text="Nombre de icono Lucide")
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["orden", "nombre"]
        verbose_name = "Categoría"

    def __str__(self):
        return self.nombre


solo_digitos = RegexValidator(r"^\d+$", "Solo dígitos.")


class Producto(models.Model):
    """Ítem del catálogo: materia prima, insumo, empaque o producto terminado."""

    class Unidad(models.TextChoices):
        KG = "kg", "Kilogramo"
        L = "L", "Litro"
        UND = "und", "Unidad"
        SACO = "saco", "Saco"
        BOT = "bot", "Botella"

    class Rotacion(models.TextChoices):
        FEFO = "FEFO", "FEFO · primero en caducar, primero en salir"
        FIFO = "FIFO", "FIFO · primero en entrar, primero en salir"

    codigo = models.CharField("Código SKU", max_length=20, unique=True)
    nombre = models.CharField(max_length=120)
    categoria = models.ForeignKey(Categoria, on_delete=models.PROTECT, related_name="productos")
    linea = models.CharField(max_length=10, choices=Linea.choices)
    imagen = models.ImageField(upload_to="productos/%Y/", blank=True, null=True,
                               help_text="Fotografía real del producto (recomendado 1200×900 px, JPG/WebP).")
    imagen_alt = models.CharField("Texto alternativo de la imagen", max_length=200, blank=True)
    descripcion_corta = models.CharField(max_length=240, blank=True)
    descripcion_tecnica = models.TextField(blank=True)
    flujo_operativo = models.JSONField(default=list, blank=True,
                                       help_text='Lista ordenada de etapas, p. ej. ["Recepción", "Análisis PC-1"]')
    parametros_tecnicos = models.JSONField(default=dict, blank=True,
                                           help_text='Especificación, p. ej. {"humedad_max_pct": 12}')
    unidad_medida = models.CharField(max_length=5, choices=Unidad.choices, default=Unidad.KG)
    contenido_neto = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True,
                                         help_text="Contenido por unidad de venta (25 kg, 0.750 L, 0.330 L).")
    presentacion = models.CharField(max_length=120, blank=True)
    graduacion_abv = models.DecimalField("Graduación alcohólica (% ABV)", max_digits=5, decimal_places=2,
                                         null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(96)])
    alergenos = models.CharField(max_length=200, blank=True)
    notas_sensoriales = models.TextField(blank=True, help_text="Notas de cata (bebidas) o pureza/uso (almidones).")
    usos_recomendados = models.TextField(blank=True)
    precio_venta = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    vida_util_dias = models.PositiveIntegerField(null=True, blank=True)
    regla_rotacion = models.CharField(max_length=4, choices=Rotacion.choices, default=Rotacion.FIFO)
    zona_wms_default = models.CharField(max_length=20, blank=True, help_text="Zona de almacenamiento por defecto.")
    stock_minimo = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    estacion_responsable = models.CharField(max_length=15, choices=Estacion.choices, default=Estacion.ALMACEN)
    publicado_tienda = models.BooleanField(default=False)
    requiere_mayoria_edad = models.BooleanField(default=False)
    activo = models.BooleanField(default=True)
    odoo_product_id = models.PositiveIntegerField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)
    # --- ERP: reposición, costos, impuestos y GS1
    stock_seguridad = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True,
                                          help_text="Vacío = se calcula si hay historial de demanda suficiente.")
    punto_reorden = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True,
                                        help_text="Vacío = se calcula con demanda diaria × tiempo de abastecimiento.")
    lead_time_dias = models.PositiveSmallIntegerField("Tiempo de abastecimiento (días)", null=True, blank=True,
                                                      help_text="Vacío = se toma del historial de órdenes de compra.")
    costo_promedio = models.DecimalField(max_digits=14, decimal_places=4, default=0,
                                         help_text="Costo promedio ponderado (informativo; la valoración es por lote).")
    tarifa_iva_pct = models.DecimalField("Tarifa IVA (%)", max_digits=5, decimal_places=2, default=Decimal("15"),
                                         help_text="Valide la tarifa con el SRI. ICE de bebidas no se calcula aún.")
    gtin13 = models.CharField("GTIN-13 (EAN-13)", max_length=13, blank=True, null=True, unique=True,
                              validators=[solo_digitos],
                              help_text="Código GS1 de la unidad de consumo. Base del GTIN-14 de sus cajas.")

    class Meta:
        ordering = ["categoria__orden", "codigo"]
        indexes = [models.Index(fields=["linea", "activo"])]

    def __str__(self):
        return f"{self.codigo} · {self.nombre}"

    @property
    def es_bebida_alcoholica(self):
        return bool(self.graduacion_abv and self.graduacion_abv > Decimal("0.5"))

    @property
    def es_producto_terminado(self):
        return self.categoria.tipo == Categoria.Tipo.PRODUCTO_TERMINADO

    def stock_total(self):
        return Existencia.objects.filter(lote__producto=self).aggregate(t=Sum("cantidad"))["t"] or CERO

    def stock_reservado(self):
        return Reserva.objects.filter(lote__producto=self, activa=True).aggregate(t=Sum("cantidad"))["t"] or CERO

    def stock_disponible(self):
        """Liberado, en bodega y no reservado."""
        libre = (Existencia.objects.filter(lote__producto=self, lote__estado=Lote.Estado.LIBERADO)
                 .aggregate(t=Sum("cantidad"))["t"] or CERO)
        return libre - self.stock_reservado()

    def get_absolute_url(self):
        return reverse("core:producto_detalle", args=[self.codigo])


# =============================================================================
# 1. ABASTECIMIENTO Y PROVEEDORES
# =============================================================================
class Proveedor(models.Model):
    class Tipo(models.TextChoices):
        INTERNO = "INTERNO", "Interno UPEC (centro experimental / unidad productiva)"
        EXTERNO = "EXTERNO", "Externo"

    codigo = models.CharField(max_length=20, unique=True)
    nombre = models.CharField(max_length=150)
    tipo = models.CharField(max_length=8, choices=Tipo.choices, default=Tipo.EXTERNO)
    unidad_upec = models.CharField(max_length=120, blank=True, help_text="Para internos: granja, centro o carrera.")
    ruc = models.CharField("RUC / Cédula", max_length=13, blank=True)
    contacto = models.CharField(max_length=120, blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    direccion = models.CharField(max_length=200, blank=True)
    ciudad = models.CharField(max_length=80, blank=True)
    lead_time_acordado_dias = models.PositiveSmallIntegerField(null=True, blank=True)
    insumos = models.ManyToManyField(Producto, blank=True, related_name="proveedores",
                                     help_text="Materias primas e insumos que suministra.")
    activo = models.BooleanField(default=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nombre"]
        verbose_name_plural = "Proveedores"
        indexes = [models.Index(fields=["tipo", "activo"])]

    def __str__(self):
        return f"{self.codigo} · {self.nombre}"


class OrdenCompra(models.Model):
    class Estado(models.TextChoices):
        BORRADOR = "BORRADOR", "Borrador"
        APROBADA = "APROBADA", "Aprobada / emitida"
        PARCIAL = "PARCIAL", "Recibida parcialmente"
        RECIBIDA = "RECIBIDA", "Recibida completa"
        CERRADA = "CERRADA", "Cerrada"
        ANULADA = "ANULADA", "Anulada"

    codigo = models.CharField(max_length=24, unique=True)
    proveedor = models.ForeignKey(Proveedor, on_delete=models.PROTECT, related_name="ordenes_compra")
    estado = models.CharField(max_length=8, choices=Estado.choices, default=Estado.BORRADOR, db_index=True)
    fecha_emision = models.DateField(default=timezone.localdate)
    fecha_entrega_prometida = models.DateField()
    fecha_cierre = models.DateField(null=True, blank=True)
    creada_por = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="ocs_creadas")
    aprobada_por = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name="ocs_aprobadas")
    fecha_aprobacion = models.DateTimeField(null=True, blank=True)
    origen = models.CharField(max_length=120, blank=True,
                              help_text="Por qué se compra: necesidad detectada, orden de producción, reposición…")
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_emision", "-id"]
        verbose_name = "Orden de compra"
        verbose_name_plural = "Órdenes de compra"
        constraints = [models.CheckConstraint(condition=Q(fecha_entrega_prometida__gte=F("fecha_emision")),
                                              name="oc_entrega_posterior_emision")]

    def __str__(self):
        return f"{self.codigo} · {self.proveedor.nombre}"

    @property
    def modulo(self):
        return Modulo.ABASTECIMIENTO

    @property
    def total(self):
        return sum((d.subtotal for d in self.detalles.all()), CERO)

    def get_absolute_url(self):
        return reverse("core:oc_detalle", args=[self.pk])


class DetalleOrdenCompra(models.Model):
    orden = models.ForeignKey(OrdenCompra, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="lineas_compra")
    cantidad = models.DecimalField(max_digits=12, decimal_places=3)
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=4)
    cantidad_recibida = models.DecimalField(max_digits=12, decimal_places=3, default=0,
                                            help_text="Acumulado aceptado (lo mantiene el servicio de recepción).")

    class Meta:
        verbose_name = "Línea de orden de compra"
        constraints = [
            models.CheckConstraint(condition=Q(cantidad__gt=0), name="oc_linea_cantidad_positiva"),
            models.CheckConstraint(condition=Q(costo_unitario__gte=0), name="oc_linea_costo_no_negativo"),
            models.CheckConstraint(condition=Q(cantidad_recibida__gte=0), name="oc_linea_recibido_no_negativo"),
        ]

    def __str__(self):
        return f"{self.orden.codigo} · {self.producto.codigo} × {self.cantidad}"

    @property
    def subtotal(self):
        return (self.cantidad * self.costo_unitario).quantize(Decimal("0.01"))

    @property
    def pendiente(self):
        return max(self.cantidad - self.cantidad_recibida, CERO)


class RecepcionCompra(models.Model):
    """Llegada física de una línea de OC: inspección + lote MP + entrada a Kardex + asiento."""
    codigo = models.CharField(max_length=24, unique=True)
    linea = models.ForeignKey(DetalleOrdenCompra, on_delete=models.PROTECT, related_name="recepciones")
    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    cantidad_recibida = models.DecimalField(max_digits=12, decimal_places=3)
    cantidad_aceptada = models.DecimalField(max_digits=12, decimal_places=3)
    cantidad_rechazada = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    lote = models.OneToOneField("Lote", on_delete=models.PROTECT, null=True, blank=True, related_name="recepcion")
    ubicacion = models.ForeignKey("UbicacionWMS", on_delete=models.PROTECT)
    inspeccion = models.JSONField(default=dict, blank=True, help_text="Variables de inspección (PC-1 en tubérculos).")
    conforme = models.BooleanField(default=True)
    desviaciones = models.JSONField(default=list, blank=True)
    recibido_por = models.ForeignKey(USER, on_delete=models.PROTECT)
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "Recepción de compra"
        verbose_name_plural = "Recepciones de compra"
        constraints = [
            models.CheckConstraint(condition=Q(cantidad_recibida__gt=0), name="recepcion_cantidad_positiva"),
            models.CheckConstraint(condition=Q(cantidad_aceptada__gte=0) & Q(cantidad_rechazada__gte=0),
                                   name="recepcion_no_negativa"),
            models.CheckConstraint(
                condition=Q(cantidad_recibida=F("cantidad_aceptada") + F("cantidad_rechazada")),
                name="recepcion_cuadra"),
        ]

    def __str__(self):
        return self.codigo

    @property
    def a_tiempo(self):
        return timezone.localtime(self.fecha).date() <= self.linea.orden.fecha_entrega_prometida

    @property
    def dias_abastecimiento(self):
        return (timezone.localtime(self.fecha).date() - self.linea.orden.fecha_emision).days

    @property
    def estacion_responsable(self):
        return Estacion.RECEPCION


# =============================================================================
# 3. INVENTARIOS · ubicaciones (se declaran antes por dependencias)
# =============================================================================
class Zona(models.TextChoices):
    REC = "ZONA-REC", "Recepción y pesaje de tubérculos"
    TANQUES = "ZONA-TANQUES", "Sala de fermentación"
    DEST = "ZONA-DEST", "Alambiques y destilación"
    SEC = "ZONA-SEC", "Túnel de secado de almidones"
    ALM_SECOS = "ZONA-ALM-SECOS", "Bodega de sacos de almidón"
    LIC_PT = "ZONA-LIC-PT", "Bodega de licores (acceso controlado)"
    FRIO = "ZONA-FRIO", "Almacén frío de insumos"
    EMP = "ZONA-EMP", "Bodega de empaques"
    MER = "ZONA-MER", "Mermas, pulpa y cabezas/colas"
    DESP = "ZONA-DESP", "Andén de despacho al CEDI"


ZONA_ESTACION = {
    Zona.REC: Estacion.RECEPCION, Zona.TANQUES: Estacion.FERMENTACION, Zona.DEST: Estacion.DESTILACION,
    Zona.SEC: Estacion.ALMIDONES, Zona.ALM_SECOS: Estacion.ALMACEN, Zona.LIC_PT: Estacion.ALMACEN,
    Zona.FRIO: Estacion.ALMACEN, Zona.EMP: Estacion.ALMACEN, Zona.MER: Estacion.ALMACEN, Zona.DESP: Estacion.ALMACEN,
}


class UbicacionWMS(models.Model):
    """Ubicación física codificada ZONA-RACK-NIVEL-POSICION."""
    zona = models.CharField(max_length=20, choices=Zona.choices)
    rack = models.CharField(max_length=4, default="R01")
    nivel = models.CharField(max_length=3, default="N1")
    posicion = models.CharField(max_length=4, default="P01")
    codigo = models.CharField(max_length=40, unique=True, editable=False)
    descripcion = models.CharField(max_length=120, blank=True)
    capacidad = models.DecimalField(max_digits=12, decimal_places=3, default=0, help_text="En unidad de la zona")
    unidad_capacidad = models.CharField(max_length=10, default="kg")
    acceso_restringido = models.BooleanField(default=False)
    temperatura_controlada = models.BooleanField(default=False)
    activa = models.BooleanField(default=True)

    class Meta:
        ordering = ["zona", "rack", "nivel", "posicion"]
        verbose_name = "Ubicación WMS"
        verbose_name_plural = "Ubicaciones WMS"
        constraints = [models.UniqueConstraint(fields=["zona", "rack", "nivel", "posicion"], name="ubicacion_unica")]

    def save(self, *args, **kwargs):
        self.codigo = f"{self.zona}-{self.rack}-{self.nivel}-{self.posicion}"
        if self.zona == Zona.LIC_PT:
            self.acceso_restringido = True
        super().save(*args, **kwargs)

    def __str__(self):
        return self.codigo

    @property
    def estacion_responsable(self):
        return ZONA_ESTACION.get(self.zona, Estacion.ALMACEN)


# =============================================================================
# 2. PRODUCCIÓN Y CONTROL DEL PROCESO
# =============================================================================
class Equipo(models.Model):
    class Tipo(models.TextChoices):
        TANQUE = "TANQUE", "Tanque de fermentación"
        ALAMBIQUE = "ALAMBIQUE", "Alambique fraccionado"
        SECADOR = "SECADOR", "Secador / túnel"
        RALLADOR = "RALLADOR", "Ralladora / desintegrador"
        SEDIMENTADOR = "SEDIMENT", "Sedimentador / centrífuga"
        MACERADOR = "MACERADOR", "Tanque de maceración"
        LLENADORA = "LLENADORA", "Llenadora / envasadora"

    class EstadoEquipo(models.TextChoices):
        LIBRE = "LIBRE", "Libre"
        OPERANDO = "OPERANDO", "Operando"
        ALERTA = "ALERTA", "En alerta"
        LIMPIEZA = "LIMPIEZA", "En limpieza (CIP)"
        MANTENIMIENTO = "MANT", "Mantenimiento"

    codigo = models.CharField(max_length=20, unique=True)
    nombre = models.CharField(max_length=80)
    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    estacion = models.CharField(max_length=15, choices=Estacion.choices)
    ubicacion = models.ForeignKey(UbicacionWMS, on_delete=models.SET_NULL, null=True, blank=True)
    capacidad = models.DecimalField(max_digits=10, decimal_places=2, help_text="Litros o kg")
    unidad_capacidad = models.CharField(max_length=5, default="L")
    nivel_actual = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    estado = models.CharField(max_length=10, choices=EstadoEquipo.choices, default=EstadoEquipo.LIBRE)
    dispositivo_iot = models.CharField(max_length=40, blank=True,
                                       help_text="ID del ESP32 (coincide con el tópico MQTT).")
    limites = models.JSONField(default=dict, blank=True,
                               help_text='Rangos por variable, p. ej. {"TEMP": [22, 26], "PH": [3.8, 4.2]}')
    capacidad_diaria = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True,
                                           help_text="Capacidad productiva por día en la unidad de salida. "
                                                     "Vacío = el indicador de capacidad no se calcula.")
    sensor_verificado = models.BooleanField(default=False,
                                            help_text="Marque solo si un dispositivo físico envió lecturas y se "
                                                      "comprobó contra un instrumento de referencia.")

    class Meta:
        ordering = ["estacion", "codigo"]

    def __str__(self):
        return f"{self.codigo} · {self.nombre}"

    @property
    def estacion_responsable(self):
        return self.estacion

    @property
    def porcentaje_llenado(self):
        if not self.capacidad:
            return 0
        return min(100, round(float(self.nivel_actual) / float(self.capacidad) * 100))

    def ultima_lectura(self, variable):
        return self.lecturas.filter(variable=variable).order_by("-timestamp").first()

    def fuera_de_rango(self, variable, valor):
        rango = self.limites.get(variable)
        if not rango or len(rango) != 2:
            return False
        lo, hi = rango
        return not (Decimal(str(lo)) <= Decimal(str(valor)) <= Decimal(str(hi)))


class RecetaInsumo(models.Model):
    """Lista de materiales: cuánto insumo consume una unidad de producto terminado."""
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="receta")
    insumo = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="usado_en")
    cantidad_por_unidad = models.DecimalField(max_digits=12, decimal_places=5,
                                              help_text="Cantidad de insumo (en su unidad) por 1 unidad del producto.")
    merma_esperada_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    class Meta:
        verbose_name = "Insumo de receta"
        verbose_name_plural = "Recetas (lista de materiales)"
        constraints = [
            models.UniqueConstraint(fields=["producto", "insumo"], name="receta_insumo_unico"),
            models.CheckConstraint(condition=Q(cantidad_por_unidad__gt=0), name="receta_cantidad_positiva"),
            models.CheckConstraint(condition=~Q(producto=F("insumo")), name="receta_no_ciclica"),
        ]

    def __str__(self):
        return f"{self.producto.codigo} ← {self.cantidad_por_unidad} {self.insumo.unidad_medida} {self.insumo.codigo}"

    def requerido(self, cantidad_producto):
        base = self.cantidad_por_unidad * Decimal(str(cantidad_producto))
        return (base * (1 + self.merma_esperada_pct / 100)).quantize(Decimal("0.001"))


class OrdenProduccion(models.Model):
    class Estado(models.TextChoices):
        PLANIFICADA = "PLAN", "Planificada"
        EN_PROCESO = "PROC", "En proceso"
        PAUSADA = "PAUSA", "Pausada"
        CERRADA = "CERRADA", "Cerrada"
        ANULADA = "ANULADA", "Anulada"

    codigo = models.CharField(max_length=24, unique=True)
    linea = models.CharField(max_length=10, choices=Linea.choices)
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="ordenes")
    cantidad_planificada = models.DecimalField(max_digits=12, decimal_places=3)
    unidad = models.CharField(max_length=5, default="kg")
    estado = models.CharField(max_length=8, choices=Estado.choices, default=Estado.PLANIFICADA)
    etapa_actual = models.CharField(max_length=15, choices=Estacion.choices, default=Estacion.RECEPCION)
    equipo = models.ForeignKey(Equipo, on_delete=models.SET_NULL, null=True, blank=True, related_name="ordenes")
    fecha_planificada = models.DateField(default=timezone.localdate)
    fecha_inicio = models.DateTimeField(null=True, blank=True)
    fecha_cierre = models.DateTimeField(null=True, blank=True)
    creada_por = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="ordenes_creadas")
    odoo_mrp_id = models.PositiveIntegerField(null=True, blank=True)
    observaciones = models.TextField(blank=True)
    responsable = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="ordenes_responsable")
    fecha_fin_planificada = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-fecha_planificada", "-id"]
        verbose_name = "Orden de producción"
        verbose_name_plural = "Órdenes de producción"
        indexes = [models.Index(fields=["estado", "fecha_planificada"])]
        constraints = [models.CheckConstraint(condition=Q(cantidad_planificada__gt=0), name="op_cantidad_positiva")]

    def __str__(self):
        return f"{self.codigo} · {self.producto.nombre}"

    @property
    def estacion_responsable(self):
        return self.etapa_actual

    def get_absolute_url(self):
        return reverse("core:orden_detalle", args=[self.pk])

    @property
    def cantidad_ejecutada(self):
        return (self.movimientos.filter(tipo=MovimientoKardex.Tipo.PRODUCCION)
                .aggregate(s=Sum("cantidad"))["s"] or CERO)

    @property
    def cumplimiento_pct(self):
        if not self.cantidad_planificada:
            return None
        return round(self.cantidad_ejecutada / self.cantidad_planificada * 100, 1)

    def balance_materia(self):
        """
        Línea A: kg de tubérculo consumido vs kg de almidón seco producido.
        Línea B: litros de alcohol puro (LAP) cargados vs recuperados en corazón (PCC-1).
        La merma incluye la registrada en el eBR (pulpa, agua de proceso) y la de Kardex.
        El rendimiento solo se calcula si entrada y salida comparten unidad.
        """
        movs = self.movimientos.all()
        unidad_salida = self.producto.unidad_medida
        consumos = movs.filter(tipo=MovimientoKardex.Tipo.CONSUMO, lote__producto__categoria__tipo="MP")
        entrada = consumos.aggregate(s=Sum("cantidad"))["s"] or CERO
        unidades_entrada = set(consumos.values_list("unidad", flat=True))
        salida = movs.filter(tipo=MovimientoKardex.Tipo.PRODUCCION).aggregate(s=Sum("cantidad"))["s"] or CERO
        merma_kdx = movs.filter(tipo=MovimientoKardex.Tipo.MERMA).aggregate(s=Sum("cantidad"))["s"] or CERO
        merma_ebr = self.registros.aggregate(s=Sum("merma"))["s"] or CERO
        merma = merma_kdx + merma_ebr
        mismo = unidades_entrada == {unidad_salida} and bool(entrada)
        r = {
            "entrada": entrada, "salida": salida, "merma": merma,
            "unidad_entrada": ", ".join(sorted(unidades_entrada)) or None, "unidad_salida": unidad_salida,
            "rendimiento_pct": round(salida / entrada * 100, 2) if mismo else None,
            "merma_pct": round(merma / entrada * 100, 2) if mismo else None,
            "no_contabilizado": (entrada - salida - merma) if mismo else None,
            "motivo": None if mismo else (
                "Sin consumos de materia prima registrados." if not entrada
                else "Entrada y salida en unidades distintas: el rendimiento másico no aplica."),
        }
        if self.linea == Linea.BEBIDA:
            cortes = CorteDestilacion.objects.filter(registro__orden=self)
            lap_in = sum((c.lap_carga for c in cortes), CERO)
            lap_cor = sum((c.lap_corazon for c in cortes), CERO)
            lap_out = sum((c.lap_total_fracciones for c in cortes), CERO)
            r.update({
                "lap_carga": round(lap_in, 3), "lap_corazon": round(lap_cor, 3), "lap_fracciones": round(lap_out, 3),
                "recuperacion_corazon_pct": round(lap_cor / lap_in * 100, 2) if lap_in else None,
                "perdida_lap_pct": round((lap_in - lap_out) / lap_in * 100, 2) if lap_in else None,
            })
        return r

    def requerimientos(self):
        """Insumos necesarios según receta para la cantidad pendiente."""
        pendiente = max(self.cantidad_planificada - self.cantidad_ejecutada, CERO)
        return [{"insumo": r.insumo, "cantidad": r.requerido(pendiente)} for r in self.producto.receta.all()]


class Lote(models.Model):
    class Tipo(models.TextChoices):
        MATERIA_PRIMA = "MP", "Lote de materia prima / insumo"
        INTERMEDIO = "INT", "Lote intermedio (mosto, lechada, destilado base)"
        TERMINADO = "PT", "Lote de producto terminado"

    class Estado(models.TextChoices):
        CUARENTENA = "CUARENTENA", "Cuarentena"
        LIBERADO = "LIBERADO", "Liberado"
        RETENIDO = "RETENIDO", "Retenido (no conforme)"
        RECHAZADO = "RECHAZADO", "Rechazado"
        AGOTADO = "AGOTADO", "Agotado / despachado"

    codigo = models.CharField(max_length=30, unique=True)
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="lotes")
    orden = models.ForeignKey(OrdenProduccion, on_delete=models.PROTECT, null=True, blank=True, related_name="lotes")
    tipo = models.CharField(max_length=3, choices=Tipo.choices)
    lotes_origen = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="lotes_derivados",
                                          help_text="Genealogía: lotes que originaron este lote.")
    cantidad_inicial = models.DecimalField(max_digits=12, decimal_places=3)
    unidad = models.CharField(max_length=5, default="kg")
    fecha_elaboracion = models.DateField(default=timezone.localdate)
    fecha_caducidad = models.DateField(null=True, blank=True)
    proveedor = models.CharField(max_length=120, blank=True, help_text="Texto libre heredado (v1).")
    origen_geografico = models.CharField(max_length=120, blank=True, help_text="Parroquia / cantón de origen.")
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.CUARENTENA)
    humedad_final_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    cenizas_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    abv_final = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    pcc1_conforme = models.BooleanField(null=True, blank=True, help_text="Resultado de PCC-1 (bebidas destiladas).")
    certificado_inocuidad = models.CharField(max_length=60, blank=True)
    qr_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    liberado_por = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name="lotes_liberados")
    fecha_liberacion = models.DateTimeField(null=True, blank=True)
    estacion_responsable = models.CharField(max_length=15, choices=Estacion.choices, default=Estacion.RECEPCION)
    creado = models.DateTimeField(auto_now_add=True)
    creado_por = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="lotes_creados")
    # --- ERP
    proveedor_ref = models.ForeignKey(Proveedor, on_delete=models.PROTECT, null=True, blank=True,
                                      related_name="lotes", verbose_name="Proveedor")
    costo_unitario = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True,
                                         help_text="Costo por unidad del lote (compra o costo de producción).")

    class Meta:
        ordering = ["-fecha_elaboracion", "-id"]
        indexes = [models.Index(fields=["producto", "fecha_caducidad"]), models.Index(fields=["estado"])]
        constraints = [
            models.CheckConstraint(condition=Q(cantidad_inicial__gt=0), name="lote_cantidad_positiva"),
            models.CheckConstraint(condition=Q(fecha_caducidad__isnull=True) |
                                   Q(fecha_caducidad__gte=F("fecha_elaboracion")), name="lote_caducidad_coherente"),
        ]

    def __str__(self):
        return self.codigo

    def get_absolute_url(self):
        return reverse("core:lote_detalle", args=[self.codigo])

    @property
    def stock_actual(self):
        return self.existencias.aggregate(t=Sum("cantidad"))["t"] or CERO

    @property
    def dias_para_caducar(self):
        if not self.fecha_caducidad:
            return None
        return (self.fecha_caducidad - timezone.localdate()).days

    def puede_liberarse(self):
        """(bool, motivos) según la especificación del producto."""
        motivos = []
        spec = self.producto.parametros_tecnicos or {}
        if self.tipo == Lote.Tipo.TERMINADO:
            if "humedad_max_pct" in spec:
                if self.humedad_final_pct is None:
                    motivos.append("Falta humedad final (PC-2).")
                elif self.humedad_final_pct > Decimal(str(spec["humedad_max_pct"])):
                    motivos.append(f"Humedad {self.humedad_final_pct}% > {spec['humedad_max_pct']}%.")
            if "cenizas_max_pct" in spec and self.cenizas_pct is not None:
                if self.cenizas_pct > Decimal(str(spec["cenizas_max_pct"])):
                    motivos.append(f"Cenizas {self.cenizas_pct}% > {spec['cenizas_max_pct']}%.")
            if spec.get("requiere_pcc1") and self.pcc1_conforme is not True:
                motivos.append("PCC-1 de destilación no conforme o sin registrar.")
            if self.producto.graduacion_abv and self.abv_final is not None:
                tol = Decimal(str(spec.get("tolerancia_abv", 0.5)))
                if abs(self.abv_final - self.producto.graduacion_abv) > tol:
                    motivos.append(f"ABV {self.abv_final}% fuera de ±{tol} respecto a {self.producto.graduacion_abv}%.")
        return (len(motivos) == 0, motivos)


class UnidadSerializada(models.Model):
    """Cada botella o saco con número de serie y QR propio."""

    class Estado(models.TextChoices):
        EN_BODEGA = "BODEGA", "En bodega"
        DESPACHADA = "DESPACHO", "Despachada"
        VENDIDA = "VENDIDA", "Vendida"
        BLOQUEADA = "BLOQUEO", "Bloqueada (retiro)"

    lote = models.ForeignKey(Lote, on_delete=models.CASCADE, related_name="unidades")
    serial = models.CharField(max_length=40, unique=True)
    qr_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    sello_fiscal = models.CharField(max_length=40, blank=True, help_text="Sello / timbre fiscal (bebidas).")
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.EN_BODEGA)
    ubicacion = models.ForeignKey(UbicacionWMS, on_delete=models.SET_NULL, null=True, blank=True)
    envasado_por = models.ForeignKey(USER, on_delete=models.PROTECT, null=True)
    fecha_envasado = models.DateTimeField(default=timezone.now)
    escaneado_en_despacho = models.BooleanField(default=False)
    empaque = models.ForeignKey("EmpaqueLogistico", on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="unidades_serializadas")

    class Meta:
        verbose_name = "Unidad serializada"
        verbose_name_plural = "Unidades serializadas"

    def __str__(self):
        return self.serial

    @property
    def estacion_responsable(self):
        return Estacion.ENVASADO


class ControlCalidad(models.TextChoices):
    PC1 = "PC-1", "PC-1 · Recepción de tubérculos"
    PC2 = "PC-2", "PC-2 · Secado de almidón"
    PC3 = "PC-3", "PC-3 · Inoculación de mosto"
    PCC1 = "PCC-1", "PCC-1 · Cortes de destilación"
    GENERAL = "GEN", "Registro general de etapa"


# Especificación de cada control: variable → (mín, máx, unidad). None = sin límite.
ESPECIFICACION_CONTROLES = {
    "PC-1": {"humedad_pct": (None, 82, "%"), "impurezas_pct": (None, 3, "%"), "materia_seca_pct": (18, None, "%")},
    "PC-2": {"temp_secado_c": (45, 50, "°C"), "humedad_final_pct": (None, 12, "%")},
    "PC-3": {"brix_inicial": (14, 24, "°Bx"), "ph": (Decimal("3.8"), Decimal("4.2"), "pH"), "temp_c": (22, 26, "°C")},
}


def evaluar_especificacion(control, variables):
    """Devuelve la lista de desviaciones frente a ESPECIFICACION_CONTROLES[control]."""
    desv = []
    for var, (lo, hi, unidad) in ESPECIFICACION_CONTROLES.get(control, {}).items():
        if var not in variables or variables[var] in ("", None):
            desv.append(f"{var}: sin dato")
            continue
        v = Decimal(str(variables[var]))
        if lo is not None and v < Decimal(str(lo)):
            desv.append(f"{var} = {v}{unidad} < {lo}{unidad}")
        if hi is not None and v > Decimal(str(hi)):
            desv.append(f"{var} = {v}{unidad} > {hi}{unidad}")
    return desv


class RegistroEtapa(models.Model):
    """Entrada del Registro Electrónico de Lote (eBR). Inmutable una vez firmada."""
    orden = models.ForeignKey(OrdenProduccion, on_delete=models.CASCADE, related_name="registros")
    lote = models.ForeignKey(Lote, on_delete=models.SET_NULL, null=True, blank=True, related_name="registros")
    estacion = models.CharField(max_length=15, choices=Estacion.choices)
    etapa = models.CharField(max_length=80, help_text="Ej. 'Lavado', 'Secado controlado', 'Inoculación'")
    control = models.CharField(max_length=6, choices=ControlCalidad.choices, default=ControlCalidad.GENERAL)
    equipo = models.ForeignKey(Equipo, on_delete=models.SET_NULL, null=True, blank=True)
    variables = models.JSONField(default=dict, help_text="Variables medidas: {'ph': 3.9, 'temp_c': 24}")
    cantidad_entrada = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    cantidad_salida = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    merma = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    conforme = models.BooleanField(default=True)
    desviaciones = models.JSONField(default=list, blank=True)
    observaciones = models.TextField(blank=True)
    registrado_por = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="registros_ebr")
    fecha = models.DateTimeField(default=timezone.now)
    firmado = models.BooleanField(default=False)
    aprobado_por = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name="registros_aprobados")
    fecha_aprobacion = models.DateTimeField(null=True, blank=True)
    fecha_fin = models.DateTimeField(null=True, blank=True, help_text="Fin de la etapa, si dura más de un instante.")

    class Meta:
        ordering = ["fecha"]
        verbose_name = "Registro de etapa (eBR)"
        verbose_name_plural = "Registros de etapa (eBR)"
        constraints = [
            models.CheckConstraint(condition=Q(merma__isnull=True) | Q(merma__gte=0), name="ebr_merma_no_negativa"),
            models.CheckConstraint(condition=Q(fecha_fin__isnull=True) | Q(fecha_fin__gte=F("fecha")),
                                   name="ebr_fin_posterior"),
        ]

    def __str__(self):
        return f"{self.orden.codigo} · {self.etapa} · {self.fecha:%Y-%m-%d %H:%M}"

    @property
    def estacion_responsable(self):
        return self.estacion

    @property
    def rendimiento_pct(self):
        if self.cantidad_entrada and self.cantidad_salida is not None:
            return round(self.cantidad_salida / self.cantidad_entrada * 100, 2)
        return None

    def evaluar(self):
        self.desviaciones = evaluar_especificacion(self.control, self.variables)
        self.conforme = not self.desviaciones
        return self.conforme

    def save(self, *args, **kwargs):
        if self.control in ESPECIFICACION_CONTROLES:
            self.evaluar()
        super().save(*args, **kwargs)


class CorteDestilacion(models.Model):
    """
    PCC-1: separación de cabezas / corazón / colas.
    Límites parametrizables: valídelos contra la norma INEN vigente antes de producción.
    """
    LIMITE_METANOL_MG_100ML_AA = Decimal("100")
    ABV_MIN_CORAZON = Decimal("55")
    ABV_MAX_CORAZON = Decimal("80")

    registro = models.OneToOneField(RegistroEtapa, on_delete=models.CASCADE, related_name="corte")
    alambique = models.ForeignKey(Equipo, on_delete=models.PROTECT, limit_choices_to={"tipo": "ALAMBIQUE"})
    volumen_carga_l = models.DecimalField("Volumen de vino/mosto cargado (L)", max_digits=10, decimal_places=2)
    abv_carga = models.DecimalField("ABV de la carga (%)", max_digits=5, decimal_places=2)
    cabezas_l = models.DecimalField(max_digits=10, decimal_places=2)
    abv_cabezas = models.DecimalField(max_digits=5, decimal_places=2)
    corazon_l = models.DecimalField(max_digits=10, decimal_places=2)
    abv_corazon = models.DecimalField(max_digits=5, decimal_places=2)
    colas_l = models.DecimalField(max_digits=10, decimal_places=2)
    abv_colas = models.DecimalField(max_digits=5, decimal_places=2)
    temp_vapor_corte_cabeza_c = models.DecimalField(max_digits=5, decimal_places=1)
    temp_vapor_corte_cola_c = models.DecimalField(max_digits=5, decimal_places=1)
    metanol_mg_100ml_aa = models.DecimalField("Metanol en corazón (mg/100 mL a.a.)", max_digits=8, decimal_places=2,
                                              null=True, blank=True)
    curva_termica = models.JSONField(default=list, blank=True, help_text="[[minuto, °C vapor, %ABV flujo], …]")
    conforme = models.BooleanField(default=False, editable=False)
    motivos_no_conformidad = models.JSONField(default=list, editable=False)

    class Meta:
        verbose_name = "Corte de destilación (PCC-1)"
        verbose_name_plural = "Cortes de destilación (PCC-1)"

    @staticmethod
    def _lap(litros, abv):
        return (litros or 0) * (abv or 0) / Decimal("100")

    @property
    def lap_carga(self):
        return self._lap(self.volumen_carga_l, self.abv_carga)

    @property
    def lap_corazon(self):
        return self._lap(self.corazon_l, self.abv_corazon)

    @property
    def lap_total_fracciones(self):
        return self._lap(self.cabezas_l, self.abv_cabezas) + self.lap_corazon + self._lap(self.colas_l, self.abv_colas)

    def evaluar_pcc1(self):
        m = []
        if self.metanol_mg_100ml_aa is None:
            m.append("Falta análisis de metanol en corazón.")
        elif self.metanol_mg_100ml_aa > self.LIMITE_METANOL_MG_100ML_AA:
            m.append(f"Metanol {self.metanol_mg_100ml_aa} > {self.LIMITE_METANOL_MG_100ML_AA} mg/100 mL a.a.")
        if not (self.ABV_MIN_CORAZON <= self.abv_corazon <= self.ABV_MAX_CORAZON):
            m.append(f"ABV de corazón {self.abv_corazon}% fuera de {self.ABV_MIN_CORAZON}–{self.ABV_MAX_CORAZON}%.")
        if self.cabezas_l <= 0:
            m.append("No se registró separación de cabezas.")
        if self.lap_carga and self.lap_total_fracciones > self.lap_carga * Decimal("1.02"):
            m.append("Balance de alcohol incoherente: fracciones > carga.")
        self.motivos_no_conformidad = m
        self.conforme = not m
        return self.conforme

    def save(self, *args, **kwargs):
        self.evaluar_pcc1()
        super().save(*args, **kwargs)
        RegistroEtapa.objects.filter(pk=self.registro_id).update(conforme=self.conforme,
                                                                 desviaciones=self.motivos_no_conformidad)
        if self.registro.lote_id:
            Lote.objects.filter(pk=self.registro.lote_id).update(pcc1_conforme=self.conforme)


class LecturaIoT(models.Model):
    """Lectura de proceso. `origen` separa sensor físico, registro manual y datos simulados."""

    class Variable(models.TextChoices):
        TEMP = "TEMP", "Temperatura (°C)"
        PH = "PH", "pH"
        BRIX = "BRIX", "Grados Brix"
        DENSIDAD = "DENS", "Densidad (g/mL)"
        ABV = "ABV", "% ABV en flujo"
        TEMP_VAPOR = "TVAP", "Temperatura de vapor (°C)"
        HUMEDAD = "HUM", "Humedad (%)"
        NIVEL = "NIVEL", "Nivel (L)"
        PRESION = "PRES", "Presión (bar)"

    class Origen(models.TextChoices):
        DISPOSITIVO = "DISPOSITIVO", "Dispositivo (API / MQTT)"
        MANUAL = "MANUAL", "Registro manual / asistente"
        SIMULADO = "SIMULADO", "Simulado (pruebas o demo)"

    equipo = models.ForeignKey(Equipo, on_delete=models.CASCADE, related_name="lecturas")
    orden = models.ForeignKey(OrdenProduccion, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name="lecturas")
    variable = models.CharField(max_length=6, choices=Variable.choices)
    valor = models.DecimalField(max_digits=10, decimal_places=4)
    dispositivo = models.CharField(max_length=40)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    recibido = models.DateTimeField(auto_now_add=True)
    fuera_de_rango = models.BooleanField(default=False)
    origen = models.CharField(max_length=11, choices=Origen.choices, default=Origen.DISPOSITIVO, db_index=True)
    registrado_por = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-timestamp"]
        indexes = [models.Index(fields=["equipo", "variable", "-timestamp"])]
        verbose_name = "Lectura de proceso"
        verbose_name_plural = "Lecturas de proceso"

    def __str__(self):
        return f"{self.equipo.codigo} {self.variable}={self.valor} @ {self.timestamp:%H:%M:%S}"


# =============================================================================
# 3. INVENTARIOS
# =============================================================================
class Existencia(models.Model):
    lote = models.ForeignKey(Lote, on_delete=models.CASCADE, related_name="existencias")
    ubicacion = models.ForeignKey(UbicacionWMS, on_delete=models.PROTECT, related_name="existencias")
    cantidad = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["lote", "ubicacion"], name="existencia_unica"),
            models.CheckConstraint(condition=Q(cantidad__gte=0), name="existencia_no_negativa"),
        ]

    def __str__(self):
        return f"{self.lote} @ {self.ubicacion}: {self.cantidad}"

    @property
    def valor(self):
        if self.lote.costo_unitario is None:
            return None
        return (self.cantidad * self.lote.costo_unitario).quantize(Decimal("0.01"))


class MovimientoKardex(models.Model):
    """
    Único registro de cambio de inventario. Siempre tiene documento de origen:
    recepción (ENTRADA), orden (PRODUCCION/CONSUMO), despacho/pedido (SALIDA), conteo o autorización
    (AJUSTE), reclamo (DEVOLUCION). Lo valida services.inventario.registrar_movimiento.
    """

    class Tipo(models.TextChoices):
        ENTRADA = "ENTRADA", "Entrada (recepción de compra)"
        PRODUCCION = "PRODUCCION", "Ingreso por producción"
        CONSUMO = "CONSUMO", "Consumo en producción"
        TRANSFERENCIA = "TRANSF", "Transferencia interna"
        SALIDA = "SALIDA", "Salida / despacho"
        MERMA = "MERMA", "Merma"
        AJUSTE = "AJUSTE", "Ajuste de inventario"
        DEVOLUCION = "DEVOLUCION", "Devolución de cliente"

    class MotivoMerma(models.TextChoices):
        PULPA = "PULPA", "Pulpa / fibra residual"
        CABEZAS = "CABEZAS", "Cabezas no aptas"
        COLAS = "COLAS", "Colas no aptas"
        EVAPORACION = "EVAP", "Evaporación"
        ROTURA = "ROTURA", "Rotura de envase"
        CADUCIDAD = "CADUC", "Caducidad"
        CALIDAD = "CALIDAD", "Rechazo de calidad"
        OTRO = "OTRO", "Otro"

    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    lote = models.ForeignKey(Lote, on_delete=models.PROTECT, related_name="movimientos")
    orden = models.ForeignKey(OrdenProduccion, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name="movimientos")
    despacho = models.ForeignKey("Despacho", on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="movimientos")
    cantidad = models.DecimalField(max_digits=12, decimal_places=3,
                                   help_text="Siempre positiva; el tipo define el signo.")
    unidad = models.CharField(max_length=5)
    ubicacion_origen = models.ForeignKey(UbicacionWMS, on_delete=models.PROTECT, null=True, blank=True,
                                         related_name="+")
    ubicacion_destino = models.ForeignKey(UbicacionWMS, on_delete=models.PROTECT, null=True, blank=True,
                                          related_name="+")
    motivo_merma = models.CharField(max_length=8, choices=MotivoMerma.choices, blank=True)
    saldo_lote = models.DecimalField(max_digits=12, decimal_places=3, help_text="Saldo del lote tras el movimiento.")
    referencia = models.CharField(max_length=80, blank=True)
    usuario = models.ForeignKey(USER, on_delete=models.PROTECT)
    estacion = models.CharField(max_length=15, choices=Estacion.choices)
    # --- ERP: documentos de origen y costo
    recepcion = models.ForeignKey(RecepcionCompra, on_delete=models.PROTECT, null=True, blank=True,
                                  related_name="movimientos")
    pedido = models.ForeignKey("Pedido", on_delete=models.PROTECT, null=True, blank=True, related_name="movimientos")
    conteo = models.ForeignKey("ConteoCiclico", on_delete=models.PROTECT, null=True, blank=True,
                               related_name="movimientos")
    reclamo = models.ForeignKey("Reclamo", on_delete=models.PROTECT, null=True, blank=True, related_name="movimientos")
    autorizado_por = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    costo_unitario = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        verbose_name = "Movimiento de Kardex"
        verbose_name_plural = "Kardex"
        indexes = [models.Index(fields=["tipo", "fecha"]), models.Index(fields=["lote", "fecha"])]
        constraints = [
            models.CheckConstraint(condition=Q(cantidad__gt=0), name="kardex_cantidad_positiva"),
            models.CheckConstraint(condition=Q(saldo_lote__gte=0), name="kardex_saldo_no_negativo"),
        ]

    def __str__(self):
        return f"{self.fecha:%Y-%m-%d} {self.tipo} {self.lote} {self.cantidad}"

    @property
    def estacion_responsable(self):
        return self.estacion

    @property
    def signo(self):
        if self.tipo in (self.Tipo.ENTRADA, self.Tipo.PRODUCCION, self.Tipo.DEVOLUCION):
            return 1
        if self.tipo == self.Tipo.TRANSFERENCIA:
            return 0
        if self.tipo == self.Tipo.AJUSTE:
            return 1 if self.ubicacion_destino_id else -1
        return -1

    @property
    def valor(self):
        if self.costo_unitario is None:
            return None
        return (self.cantidad * self.costo_unitario).quantize(Decimal("0.01"))


class ConteoCiclico(models.Model):
    """Conteo físico vs. registro digital; base del indicador IRA."""
    TOLERANCIA_PCT = Decimal("2.0")

    fecha = models.DateTimeField(default=timezone.now)
    ubicacion = models.ForeignKey(UbicacionWMS, on_delete=models.PROTECT)
    lote = models.ForeignKey(Lote, on_delete=models.PROTECT)
    cantidad_sistema = models.DecimalField(max_digits=12, decimal_places=3)
    cantidad_fisica = models.DecimalField(max_digits=12, decimal_places=3)
    usuario = models.ForeignKey(USER, on_delete=models.PROTECT)
    ajustado = models.BooleanField(default=False)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "Conteo cíclico"
        verbose_name_plural = "Conteos cíclicos"
        constraints = [models.CheckConstraint(condition=Q(cantidad_fisica__gte=0), name="conteo_no_negativo")]

    def __str__(self):
        return f"Conteo {self.lote} @ {self.ubicacion} ({self.fecha:%Y-%m-%d})"

    @property
    def diferencia(self):
        return self.cantidad_fisica - self.cantidad_sistema

    @property
    def exacto(self):
        if self.cantidad_sistema == 0:
            return self.cantidad_fisica == 0
        return abs(self.diferencia) / self.cantidad_sistema * 100 <= self.TOLERANCIA_PCT

    @property
    def estacion_responsable(self):
        return Estacion.ALMACEN

    @classmethod
    def ira(cls, desde=None):
        qs = cls.objects.all()
        if desde:
            qs = qs.filter(fecha__gte=desde)
        total = qs.count()
        if not total:
            return None
        return round(sum(1 for c in qs if c.exacto) / total * 100, 2)


# =============================================================================
# 5. CLIENTES, PEDIDOS Y VENTAS
# =============================================================================
class Canal(models.TextChoices):
    TIENDA_WEB = "WEB", "Tienda en línea"
    DIRECTO = "DIRECTO", "Venta directa en planta"
    DISTRIBUIDOR = "DISTRIB", "Distribuidor / mayorista"
    INSTITUCIONAL = "INSTIT", "Institucional"
    FERIA = "FERIA", "Feria / evento"


class Cliente(models.Model):
    class Tipo(models.TextChoices):
        FINAL = "FINAL", "Consumidor final"
        MINORISTA = "MINORISTA", "Minorista"
        MAYORISTA = "MAYORISTA", "Mayorista"
        INSTITUCIONAL = "INSTIT", "Institucional"

    codigo = models.CharField(max_length=20, unique=True)
    nombre = models.CharField(max_length=150)
    tipo = models.CharField(max_length=10, choices=Tipo.choices, default=Tipo.FINAL, db_index=True)
    canal = models.CharField(max_length=8, choices=Canal.choices, default=Canal.TIENDA_WEB)
    identificacion = models.CharField("RUC / Cédula", max_length=13, blank=True)
    email = models.EmailField(blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    direccion = models.CharField(max_length=200, blank=True)
    ciudad = models.CharField(max_length=80, blank=True)
    usuario = models.OneToOneField(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="cliente_erp")
    activo = models.BooleanField(default=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nombre"]
        indexes = [models.Index(fields=["canal", "tipo"])]

    def __str__(self):
        return f"{self.codigo} · {self.nombre}"


# =============================================================================
# 4. DISTRIBUCIÓN Y RUTAS
# =============================================================================
class Vehiculo(models.Model):
    placa = models.CharField(max_length=10, unique=True)
    descripcion = models.CharField(max_length=80)
    capacidad_kg = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    refrigerado = models.BooleanField(default=False)
    propio = models.BooleanField(default=True, help_text="Desmarque si es de un transportista contratado.")
    transportista = models.CharField(max_length=120, blank=True)
    costo_km = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True,
                                   help_text="Costo referencial por km (opcional).")
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["placa"]
        verbose_name = "Vehículo"

    def __str__(self):
        return f"{self.placa} · {self.descripcion}"


class Destino(models.Model):
    """Nodo de la red de distribución: CEDI, cliente o punto de venta."""

    class Tipo(models.TextChoices):
        CEDI = "CEDI", "Centro de distribución (CEDI)"
        CLIENTE = "CLIENTE", "Cliente"
        PUNTO_VENTA = "PV", "Punto de venta"

    codigo = models.CharField(max_length=20, unique=True)
    nombre = models.CharField(max_length=120)
    tipo = models.CharField(max_length=7, choices=Tipo.choices)
    cliente = models.ForeignKey(Cliente, on_delete=models.SET_NULL, null=True, blank=True, related_name="destinos")
    direccion = models.CharField(max_length=200, blank=True)
    ciudad = models.CharField(max_length=80, blank=True)
    distancia_planta_km = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True,
                                              help_text="Distancia referencial registrada a mano (no GPS).")
    latitud = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitud = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["tipo", "nombre"]

    def __str__(self):
        return f"{self.codigo} · {self.nombre}"


class Ruta(models.Model):
    """
    Agrupa despachos de un vehículo en una salida. El orden de paradas lo sugieren reglas
    (prioridad → ciudad → fecha requerida) y lo ajusta el responsable; NO hay optimización
    matemática ni GPS conectados.
    """

    class Estado(models.TextChoices):
        PLANIFICADA = "PLAN", "Planificada"
        EN_CURSO = "CURSO", "En curso"
        CERRADA = "CERRADA", "Cerrada"

    codigo = models.CharField(max_length=24, unique=True)
    fecha = models.DateField(default=timezone.localdate)
    vehiculo = models.ForeignKey(Vehiculo, on_delete=models.PROTECT, null=True, blank=True, related_name="rutas")
    responsable = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="rutas")
    estado = models.CharField(max_length=7, choices=Estado.choices, default=Estado.PLANIFICADA)
    km_inicio = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    km_fin = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        constraints = [models.CheckConstraint(
            condition=Q(km_inicio__isnull=True) | Q(km_fin__isnull=True) | Q(km_fin__gte=F("km_inicio")),
            name="ruta_km_coherente")]

    def __str__(self):
        return self.codigo

    @property
    def distancia_km(self):
        if self.km_inicio is not None and self.km_fin is not None:
            return self.km_fin - self.km_inicio
        return None

    @property
    def estacion_responsable(self):
        return Estacion.ALMACEN


class Pedido(models.Model):
    class Estado(models.TextChoices):
        CARRITO = "CARRITO", "Carrito"
        CONFIRMADO = "CONF", "Confirmado"
        RESERVADO = "RESERV", "Stock reservado"
        PAGADO = "PAGADO", "Pagado"
        DESPACHADO = "DESPACH", "Despachado"
        ENTREGADO = "ENTREG", "Entregado"
        CANCELADO = "CANCEL", "Cancelado"

    codigo = models.CharField(max_length=20, unique=True)
    usuario_web = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True,
                                    help_text="Cuenta de la tienda que hizo el pedido (si hubo).")
    nombre = models.CharField(max_length=120)
    email = models.EmailField()
    telefono = models.CharField(max_length=20, blank=True)
    direccion = models.CharField(max_length=200, blank=True)
    declara_mayor_edad = models.BooleanField(default=False)
    estado = models.CharField(max_length=8, choices=Estado.choices, default=Estado.CONFIRMADO, db_index=True)
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    creado = models.DateTimeField(auto_now_add=True)
    # --- ERP
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, null=True, blank=True, related_name="pedidos")
    canal = models.CharField(max_length=8, choices=Canal.choices, default=Canal.TIENDA_WEB)
    destino = models.ForeignKey(Destino, on_delete=models.PROTECT, null=True, blank=True, related_name="pedidos")
    fecha_requerida = models.DateField(null=True, blank=True)
    prioridad = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(3)],
                                                 help_text="1 urgente · 2 normal · 3 baja")
    vendedor = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedidos_vendidos")
    fecha_entrega = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-creado"]
        indexes = [models.Index(fields=["canal", "creado"])]

    def __str__(self):
        return self.codigo

    @property
    def modulo(self):
        return Modulo.VENTAS

    def get_absolute_url(self):
        return reverse("core:pedido_detalle", args=[self.pk])

    def recalcular_total(self):
        self.total = sum((d.subtotal for d in self.detalles.all()), CERO)
        return self.total


class DetallePedido(models.Model):
    pedido = models.ForeignKey(Pedido, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT)
    cantidad = models.PositiveIntegerField()
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    cantidad_despachada = models.DecimalField(max_digits=12, decimal_places=3, default=0)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(cantidad__gt=0), name="pedido_linea_cantidad_positiva")]

    def __str__(self):
        return f"{self.pedido.codigo} · {self.producto.codigo} × {self.cantidad}"

    @property
    def subtotal(self):
        return self.cantidad * self.precio_unitario

    @property
    def pendiente(self):
        return max(Decimal(self.cantidad) - self.cantidad_despachada, CERO)


class Reserva(models.Model):
    """Stock comprometido para un pedido (no disponible para otro) hasta su despacho o cancelación."""
    detalle_pedido = models.ForeignKey(DetallePedido, on_delete=models.CASCADE, related_name="reservas")
    lote = models.ForeignKey(Lote, on_delete=models.PROTECT, related_name="reservas")
    ubicacion = models.ForeignKey(UbicacionWMS, on_delete=models.PROTECT)
    cantidad = models.DecimalField(max_digits=12, decimal_places=3)
    activa = models.BooleanField(default=True, db_index=True)
    creada = models.DateTimeField(auto_now_add=True)
    creada_por = models.ForeignKey(USER, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(cantidad__gt=0), name="reserva_cantidad_positiva")]

    def __str__(self):
        return f"Reserva {self.lote} × {self.cantidad} ({self.detalle_pedido.pedido.codigo})"


class Despacho(models.Model):
    class Estado(models.TextChoices):
        PREPARACION = "PREP", "En preparación (picking)"
        LISTO = "LISTO", "Listo para carga"
        ENVIADO = "ENVIADO", "Despachado / en tránsito"
        CONFIRMADO = "CONFIRMADO", "Recibido por CEDI"
        ENTREGADO = "ENTREGADO", "Entregado al cliente"
        NO_ENTREGADO = "NOENTREGA", "No entregado"
        ERROR = "ERROR", "Error de sincronización"

    class Resultado(models.TextChoices):
        COMPLETO = "COMPLETO", "Entrega completa"
        PARCIAL = "PARCIAL", "Entrega parcial"
        RECHAZADO = "RECHAZADO", "Rechazado por el destino"
        FALLIDO = "FALLIDO", "No se pudo entregar"

    codigo = models.CharField(max_length=24, unique=True)
    cedi_destino = models.CharField(max_length=30, blank=True, help_text="Código del CEDI (contrato JSON).")
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PREPARACION, db_index=True)
    fecha_programada = models.DateTimeField()
    fecha_envio = models.DateTimeField(null=True, blank=True)
    transportista = models.CharField(max_length=120, blank=True)
    placa_vehiculo = models.CharField(max_length=12, blank=True)
    conductor = models.CharField(max_length=120, blank=True)
    temperatura_transporte = models.CharField(max_length=30, blank=True, default="Ambiente")
    guia_remision = models.CharField(max_length=30, blank=True)
    creado_por = models.ForeignKey(USER, on_delete=models.PROTECT)
    payload_enviado = models.JSONField(null=True, blank=True)
    respuesta_cedi = models.JSONField(null=True, blank=True)
    observaciones = models.TextField(blank=True)
    # --- ERP
    destino = models.ForeignKey(Destino, on_delete=models.PROTECT, null=True, blank=True, related_name="despachos")
    pedidos = models.ManyToManyField(Pedido, blank=True, related_name="despachos")
    vehiculo = models.ForeignKey(Vehiculo, on_delete=models.PROTECT, null=True, blank=True, related_name="despachos")
    ruta = models.ForeignKey(Ruta, on_delete=models.SET_NULL, null=True, blank=True, related_name="despachos")
    orden_en_ruta = models.PositiveSmallIntegerField(null=True, blank=True)
    responsable = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="despachos_responsable")
    prioridad = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(3)])
    fecha_entrega_real = models.DateTimeField(null=True, blank=True)
    resultado_entrega = models.CharField(max_length=9, choices=Resultado.choices, blank=True)
    recibido_por = models.CharField(max_length=120, blank=True)
    costo_logistico = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    distancia_km = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True,
                                       help_text="Registrada a mano u odómetro; no hay GPS conectado.")

    class Meta:
        ordering = ["-fecha_programada"]
        constraints = [
            models.CheckConstraint(condition=Q(costo_logistico__isnull=True) | Q(costo_logistico__gte=0),
                                   name="despacho_costo_no_negativo"),
        ]

    def __str__(self):
        return self.codigo

    @property
    def estacion_responsable(self):
        return Estacion.ALMACEN

    @property
    def es_a_cedi(self):
        return bool(self.destino and self.destino.tipo == Destino.Tipo.CEDI) or (not self.destino and self.cedi_destino)

    @property
    def a_tiempo(self):
        """None = sin fecha requerida o sin entrega registrada."""
        if not self.fecha_entrega_real:
            return None
        fechas = [p.fecha_requerida for p in self.pedidos.all() if p.fecha_requerida]
        limite = min(fechas) if fechas else timezone.localtime(self.fecha_programada).date()
        return timezone.localtime(self.fecha_entrega_real).date() <= limite

    def get_absolute_url(self):
        return reverse("core:despacho_detalle", args=[self.pk])


class DetalleDespacho(models.Model):
    despacho = models.ForeignKey(Despacho, on_delete=models.CASCADE, related_name="detalles")
    lote = models.ForeignKey(Lote, on_delete=models.PROTECT)
    ubicacion_origen = models.ForeignKey(UbicacionWMS, on_delete=models.PROTECT)
    cantidad = models.DecimalField(max_digits=12, decimal_places=3)
    unidades_empaque = models.PositiveIntegerField(default=0, help_text="Sacos o botellas.")
    codigo_palet = models.CharField(max_length=30, blank=True, help_text="Código de palet o caja.")
    pickeado = models.BooleanField(default=False)
    detalle_pedido = models.ForeignKey(DetallePedido, on_delete=models.PROTECT, null=True, blank=True,
                                       related_name="detalles_despacho")

    class Meta:
        verbose_name = "Detalle de despacho"
        constraints = [models.CheckConstraint(condition=Q(cantidad__gt=0), name="despacho_linea_positiva")]


class Venta(models.Model):
    """Comprobante de venta. El IVA usa la tarifa de cada producto; ICE aún no se calcula."""

    class Estado(models.TextChoices):
        EMITIDA = "EMITIDA", "Emitida"
        ANULADA = "ANULADA", "Anulada"

    numero = models.CharField(max_length=24, unique=True)
    pedido = models.OneToOneField(Pedido, on_delete=models.PROTECT, null=True, blank=True, related_name="venta")
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="ventas")
    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    canal = models.CharField(max_length=8, choices=Canal.choices)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    iva = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    estado = models.CharField(max_length=7, choices=Estado.choices, default=Estado.EMITIDA)
    emitida_por = models.ForeignKey(USER, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-fecha"]
        constraints = [
            models.CheckConstraint(condition=Q(subtotal__gte=0) & Q(iva__gte=0), name="venta_no_negativa"),
            models.CheckConstraint(condition=Q(total=F("subtotal") + F("iva")), name="venta_total_cuadra"),
        ]

    def __str__(self):
        return f"{self.numero} · {self.cliente.nombre}"


class Reclamo(models.Model):
    class Tipo(models.TextChoices):
        RECLAMO = "RECLAMO", "Reclamo de calidad"
        NOVEDAD = "NOVEDAD", "Novedad de entrega"
        DEVOLUCION = "DEVOL", "Devolución"
        RETIRO = "RETIRO", "Retiro de mercado"

    class Estado(models.TextChoices):
        ABIERTO = "ABIERTO", "Abierto"
        ANALISIS = "ANALISIS", "En análisis"
        RESUELTO = "RESUELTO", "Resuelto"
        RECHAZADO = "RECHAZADO", "Rechazado"

    codigo = models.CharField(max_length=24, unique=True)
    tipo = models.CharField(max_length=7, choices=Tipo.choices, db_index=True)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, null=True, blank=True, related_name="reclamos")
    pedido = models.ForeignKey(Pedido, on_delete=models.PROTECT, null=True, blank=True, related_name="reclamos")
    lote = models.ForeignKey(Lote, on_delete=models.PROTECT, null=True, blank=True, related_name="reclamos")
    unidad = models.ForeignKey(UnidadSerializada, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="reclamos")
    descripcion = models.TextField()
    cantidad_devuelta = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    estado = models.CharField(max_length=9, choices=Estado.choices, default=Estado.ABIERTO, db_index=True)
    resolucion = models.TextField(blank=True)
    registrado_por = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="reclamos_registrados")
    fecha = models.DateTimeField(default=timezone.now)
    fecha_cierre = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-fecha"]
        constraints = [models.CheckConstraint(condition=Q(cantidad_devuelta__gte=0), name="reclamo_cantidad_no_negativa")]

    def __str__(self):
        return f"{self.codigo} · {self.get_tipo_display()}"


# =============================================================================
# 7. CONTABILIDAD
# =============================================================================
class CuentaContable(models.Model):
    class Tipo(models.TextChoices):
        ACTIVO = "ACTIVO", "Activo"
        PASIVO = "PASIVO", "Pasivo"
        PATRIMONIO = "PATRIM", "Patrimonio"
        INGRESO = "INGRESO", "Ingreso"
        COSTO = "COSTO", "Costo"
        GASTO = "GASTO", "Gasto"

    codigo = models.CharField(max_length=20, unique=True)
    nombre = models.CharField(max_length=120)
    tipo = models.CharField(max_length=7, choices=Tipo.choices)
    padre = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="hijas")
    acepta_movimiento = models.BooleanField(default=True)
    activa = models.BooleanField(default=True)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "Cuenta contable"
        verbose_name_plural = "Plan de cuentas"

    def __str__(self):
        return f"{self.codigo} {self.nombre}"

    @property
    def naturaleza_deudora(self):
        return self.tipo in (self.Tipo.ACTIVO, self.Tipo.COSTO, self.Tipo.GASTO)


class AsientoContable(models.Model):
    class Origen(models.TextChoices):
        COMPRA = "COMPRA", "Compra / recepción"
        CONSUMO = "CONSUMO", "Consumo en producción"
        PRODUCCION = "PRODUCC", "Ingreso de producción"
        MERMA = "MERMA", "Merma"
        AJUSTE = "AJUSTE", "Ajuste de inventario"
        TRANSFER_CEDI = "CEDI", "Traslado a CEDI"
        COSTO_VENTA = "COSTOVTA", "Costo de ventas"
        VENTA = "VENTA", "Venta"
        DEVOLUCION = "DEVOL", "Devolución"
        LOGISTICA = "LOGIST", "Costo logístico"
        MANUAL = "MANUAL", "Manual"

    numero = models.CharField(max_length=20, unique=True)
    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    descripcion = models.CharField(max_length=200)
    origen = models.CharField(max_length=8, choices=Origen.choices, db_index=True)
    movimiento = models.ForeignKey(MovimientoKardex, on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="asientos")
    recepcion = models.ForeignKey(RecepcionCompra, on_delete=models.PROTECT, null=True, blank=True,
                                  related_name="asientos")
    venta = models.ForeignKey(Venta, on_delete=models.PROTECT, null=True, blank=True, related_name="asientos")
    despacho = models.ForeignKey(Despacho, on_delete=models.PROTECT, null=True, blank=True, related_name="asientos")
    reclamo = models.ForeignKey(Reclamo, on_delete=models.PROTECT, null=True, blank=True, related_name="asientos")
    orden = models.ForeignKey(OrdenProduccion, on_delete=models.PROTECT, null=True, blank=True,
                              related_name="asientos")
    anulado = models.BooleanField(default=False)
    creado_por = models.ForeignKey(USER, on_delete=models.PROTECT)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha", "-id"]
        verbose_name = "Asiento contable"
        verbose_name_plural = "Libro diario"

    def __str__(self):
        return f"{self.numero} · {self.descripcion}"

    @property
    def total_debe(self):
        return self.lineas.aggregate(s=Sum("debe"))["s"] or CERO

    @property
    def total_haber(self):
        return self.lineas.aggregate(s=Sum("haber"))["s"] or CERO

    @property
    def cuadrado(self):
        return self.total_debe == self.total_haber


class LineaAsiento(models.Model):
    asiento = models.ForeignKey(AsientoContable, on_delete=models.CASCADE, related_name="lineas")
    cuenta = models.ForeignKey(CuentaContable, on_delete=models.PROTECT, related_name="lineas")
    debe = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    haber = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    detalle = models.CharField(max_length=160, blank=True)

    class Meta:
        verbose_name = "Línea de asiento"
        constraints = [
            models.CheckConstraint(condition=Q(debe__gte=0) & Q(haber__gte=0), name="linea_no_negativa"),
            models.CheckConstraint(condition=(Q(debe=0) & Q(haber__gt=0)) | (Q(haber=0) & Q(debe__gt=0)),
                                   name="linea_debe_xor_haber"),
        ]


# =============================================================================
# T. TRAZABILIDAD QR / ITF-14
# =============================================================================
def digito_control_gs1(digitos: str) -> int:
    """Dígito de control GS1 (módulo 10, pesos 3-1 desde la derecha)."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digitos)))
    return (10 - total % 10) % 10


def validar_gtin14(valor: str):
    if not (isinstance(valor, str) and len(valor) == 14 and valor.isdigit()):
        raise ValidationError("El ITF-14 / GTIN-14 debe tener 14 dígitos.")
    if digito_control_gs1(valor[:13]) != int(valor[13]):
        raise ValidationError(f"Dígito de control inválido en {valor}.")


class PresentacionLogistica(models.Model):
    """
    Tipo de caja o bulto (p. ej. «Caja 12 × 750 ml»). Su GTIN-14 es el número que se imprime como
    código ITF-14: identifica el TIPO de caja, no la caja física. Cada caja física es un
    EmpaqueLogistico con su propio código y QR, que la vincula con el lote.
    """
    producto = models.ForeignKey(Producto, on_delete=models.PROTECT, related_name="presentaciones")
    indicador = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(8)],
                                                 help_text="Dígito indicador GS1 (1–8) que distingue niveles de empaque.")
    descripcion = models.CharField(max_length=80)
    unidades_por_empaque = models.PositiveIntegerField()
    peso_bruto_kg = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)
    gtin14 = models.CharField("GTIN-14 (ITF-14)", max_length=14, unique=True, validators=[validar_gtin14])

    class Meta:
        verbose_name = "Presentación logística (ITF-14)"
        verbose_name_plural = "Presentaciones logísticas (ITF-14)"
        constraints = [
            models.UniqueConstraint(fields=["producto", "indicador"], name="presentacion_indicador_unico"),
            models.CheckConstraint(condition=Q(unidades_por_empaque__gt=0), name="presentacion_unidades_positivas"),
        ]

    def __str__(self):
        return f"{self.gtin14} · {self.descripcion}"

    def clean(self):
        validar_gtin14(self.gtin14)


class EmpaqueLogistico(models.Model):
    """Caja / bulto físico: vincula ITF-14 + lote + unidades contenidas + ubicación + despacho."""

    class Estado(models.TextChoices):
        ARMADO = "ARMADO", "Armado en envasado"
        BODEGA = "BODEGA", "En bodega"
        DESPACHADO = "DESPACH", "Despachado"
        ENTREGADO = "ENTREG", "Entregado"
        ANULADO = "ANULADO", "Anulado / desarmado"

    codigo = models.CharField("Código de caja", max_length=24, unique=True)
    presentacion = models.ForeignKey(PresentacionLogistica, on_delete=models.PROTECT, related_name="empaques")
    lote = models.ForeignKey(Lote, on_delete=models.PROTECT, related_name="empaques")
    unidades = models.PositiveIntegerField(help_text="Unidades de consumo contenidas.")
    estado = models.CharField(max_length=7, choices=Estado.choices, default=Estado.BODEGA, db_index=True)
    ubicacion = models.ForeignKey(UbicacionWMS, on_delete=models.SET_NULL, null=True, blank=True)
    despacho = models.ForeignKey(Despacho, on_delete=models.SET_NULL, null=True, blank=True, related_name="empaques")
    escaneado_en_carga = models.BooleanField(default=False)
    qr_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    creado_por = models.ForeignKey(USER, on_delete=models.PROTECT)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Empaque logístico (caja)"
        verbose_name_plural = "Empaques logísticos (cajas)"
        indexes = [models.Index(fields=["presentacion", "lote"])]
        constraints = [models.CheckConstraint(condition=Q(unidades__gt=0), name="empaque_unidades_positivas")]

    def __str__(self):
        return f"{self.codigo} ({self.presentacion.gtin14} · {self.lote.codigo})"

    @property
    def itf14(self):
        return self.presentacion.gtin14

    @property
    def estacion_responsable(self):
        return Estacion.ENVASADO


# =============================================================================
# A. ASISTENTES (chat escrito y por voz)
# =============================================================================
class ConversacionChat(models.Model):
    modulo = models.CharField(max_length=7, db_index=True, help_text="ABAST, PROD, …, o CLIENTE para la tienda.")
    usuario = models.ForeignKey(USER, on_delete=models.CASCADE, null=True, blank=True, related_name="conversaciones")
    session_key = models.CharField(max_length=40, blank=True, db_index=True)
    accion_pendiente = models.JSONField(null=True, blank=True, help_text="Acción propuesta a la espera de confirmación.")
    creada = models.DateTimeField(auto_now_add=True)
    actualizada = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-actualizada"]
        verbose_name = "Conversación del asistente"
        verbose_name_plural = "Conversaciones del asistente"


class MensajeChat(models.Model):
    class Autor(models.TextChoices):
        USUARIO = "USUARIO", "Usuario"
        ASISTENTE = "ASIST", "Asistente"

    class Canal(models.TextChoices):
        TEXTO = "TEXTO", "Texto"
        VOZ = "VOZ", "Voz (transcripción)"

    conversacion = models.ForeignKey(ConversacionChat, on_delete=models.CASCADE, related_name="mensajes")
    autor = models.CharField(max_length=7, choices=Autor.choices)
    canal = models.CharField(max_length=5, choices=Canal.choices, default=Canal.TEXTO)
    texto = models.TextField()
    intencion = models.CharField(max_length=30, blank=True)
    datos = models.JSONField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["creado", "id"]


# =============================================================================
# 6. AUDITORÍA
# =============================================================================
class RegistroAuditoria(models.Model):
    class Accion(models.TextChoices):
        CREAR = "CREAR", "Creación"
        EDITAR = "EDITAR", "Edición"
        ELIMINAR = "ELIMINAR", "Eliminación"
        LIBERAR = "LIBERAR", "Liberación de lote"
        RECHAZAR = "RECHAZAR", "Rechazo / retención"
        DENEGADO = "DENEGADO", "Intento denegado"
        LOGIN = "LOGIN", "Inicio de sesión"
        LOGOUT = "LOGOUT", "Cierre de sesión"
        LOGIN_FALLIDO = "LOGIN_KO", "Inicio de sesión fallido"
        EXPORTAR = "EXPORTAR", "Exportación de informe"
        API = "API", "Integración API"
        AUTORIZAR = "AUTORIZAR", "Autorización"
        ASISTENTE = "ASISTENTE", "Acción por asistente"

    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    usuario = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True)
    username = models.CharField(max_length=150, blank=True, help_text="Se conserva aunque se borre el usuario.")
    rol = models.CharField(max_length=10, blank=True)
    estacion_usuario = models.CharField(max_length=15, blank=True)
    accion = models.CharField(max_length=10, choices=Accion.choices)
    modelo = models.CharField(max_length=60, blank=True)
    objeto_id = models.CharField(max_length=40, blank=True)
    objeto_repr = models.CharField(max_length=200, blank=True)
    estacion_objeto = models.CharField(max_length=15, blank=True)
    cambios = models.JSONField(default=dict, blank=True, help_text="{campo: [antes, después]}")
    sobrescritura_admin = models.BooleanField(default=False,
                                              help_text="Un administrador modificó un dato registrado por otro usuario.")
    ip = models.GenericIPAddressField(null=True, blank=True)
    detalle = models.CharField(max_length=255, blank=True)
    modulo = models.CharField(max_length=6, choices=Modulo.choices, blank=True, db_index=True)

    class Meta:
        ordering = ["-timestamp"]
        verbose_name = "Registro de auditoría"
        verbose_name_plural = "Bitácora de auditoría"
        indexes = [models.Index(fields=["usuario", "-timestamp"]), models.Index(fields=["modelo", "objeto_id"])]

    def __str__(self):
        return f"{self.timestamp:%Y-%m-%d %H:%M} {self.username} {self.accion} {self.objeto_repr}"

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("La bitácora de auditoría es de solo inserción.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("La bitácora de auditoría no se puede eliminar.")
