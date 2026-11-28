"""
Carga los maestros de BAKELY y, con --demo, cuatro meses de operación coherente entre módulos.

    python manage.py seed_bakely                 # maestros (idempotente)
    python manage.py seed_bakely --demo          # + operación de ejemplo (solo si la base no tiene compras)
    python manage.py seed_bakely --password MiClave2026!

Todo lo de --demo pasa por la capa de servicios (los mismos permisos, Kardex, costeo y asientos que la
aplicación). Las lecturas de sensores de la demo se marcan con origen SIMULADO.
Los nombres de proveedores y clientes son ficticios.
"""
import random
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import (
    Canal, Categoria, Cliente, Despacho, Destino, Equipo, Estacion, LecturaIoT, Lote, OrdenCompra, OrdenProduccion,
    PerfilUsuario, Producto, Proveedor, RecetaInsumo, Reclamo, Rol, UbicacionWMS, Vehiculo, Zona,
)
from core.services import abastecimiento as abast
from core.services import distribucion as dist
from core.services import inventario as inv
from core.services import produccion as prod
from core.services import trazabilidad as traz
from core.services import ventas as vtas
from core.services.contabilidad import asegurar_plan_cuentas
from core.services.iot import procesar_lectura_iot

User = get_user_model()
D = Decimal

CATEGORIAS = [
    ("tuberculos", "Tubérculos para almidón", "MP", "ALMIDON", "sprout"),
    ("insumos-fermentacion", "Insumos de fermentación", "INS", "BEBIDA", "flask-conical"),
    ("empaques", "Envases y empaques", "EMP", "COMUN", "package"),
    ("almidones", "Almidones Andinos", "PT", "ALMIDON", "wheat"),
    ("licores-destilados", "Licores destilados", "PT", "BEBIDA", "wine"),
    ("bebidas-fermentadas", "Bebidas fermentadas", "PT", "BEBIDA", "beer"),
]

PRODUCTOS = [
    dict(codigo="MP-TUB-001", nombre="Papa Andina para Almidón", cat="tuberculos", linea="ALMIDON",
         unidad_medida="kg", regla_rotacion="FIFO", zona_wms_default="ZONA-REC", estacion_responsable="RECEPCION",
         imagen_alt="Tubérculos seleccionados de papa andina en tolva de lavado",
         descripcion_corta="Papa seleccionada por materia seca de productores del Carchi.",
         descripcion_tecnica="Solanum tuberosum, variedades andinas. Se recibe a granel, se pesa e inspecciona en PC-1.",
         flujo_operativo=["Recepción y pesaje", "Análisis PC-1", "Lavado", "Rallado"],
         parametros_tecnicos={"humedad_max_pct": 82, "impurezas_max_pct": 3, "materia_seca_min_pct": 18},
         vida_util_dias=15, stock_minimo=D("500"), tarifa_iva_pct=D("0")),
    dict(codigo="MP-TUB-005", nombre="Yuca para Almidón Agrio", cat="tuberculos", linea="ALMIDON",
         unidad_medida="kg", regla_rotacion="FIFO", zona_wms_default="ZONA-REC", estacion_responsable="RECEPCION",
         imagen_alt="Raíces de yuca frescas y peladas", descripcion_corta="Yuca fresca para sedimentación.",
         descripcion_tecnica="Manihot esculenta. Procesar antes de 48 h de cosechada.",
         flujo_operativo=["Recepción", "Pelado", "Rallado", "Sedimentación"],
         parametros_tecnicos={"materia_seca_min_pct": 30}, vida_util_dias=4, tarifa_iva_pct=D("0")),
    dict(codigo="MP-LEV-002", nombre="Levadura Enológica Seleccionada", cat="insumos-fermentacion", linea="BEBIDA",
         unidad_medida="kg", regla_rotacion="FEFO", zona_wms_default="ZONA-FRIO", estacion_responsable="FERMENTACION",
         imagen_alt="Empaque hermético al vacío de levadura seca activa",
         descripcion_corta="Saccharomyces cerevisiae seca activa al vacío.",
         descripcion_tecnica="Conservar a 4–8 °C. Rehidratar a 35–38 °C antes de inocular.",
         flujo_operativo=["Almacén frío", "Reactivación", "Inoculación en tanque"],
         parametros_tecnicos={"temp_almacen_c": [4, 8]}, vida_util_dias=540, stock_minimo=D("0.5")),
    dict(codigo="EMP-BOT-003", nombre="Botella de Vidrio 750 ml con Tapa", cat="empaques", linea="BEBIDA",
         unidad_medida="und", regla_rotacion="FIFO", zona_wms_default="ZONA-EMP", estacion_responsable="ENVASADO",
         imagen_alt="Botella de vidrio transparente de 750 ml con corcho sintético",
         descripcion_corta="Botella flint de 750 ml con corcho sintético.",
         descripcion_tecnica="Vidrio tipo III, boca para corcho de 19 mm.",
         flujo_operativo=["Inspección física", "Enjuague", "Línea de llenado"], stock_minimo=D("100")),
    dict(codigo="EMP-SAC-004", nombre="Saco Multicapa 25 kg para Almidón", cat="empaques", linea="ALMIDON",
         unidad_medida="und", regla_rotacion="FIFO", zona_wms_default="ZONA-EMP", estacion_responsable="ENVASADO",
         imagen_alt="Saco de papel kraft multicapa con barrera antihumedad",
         descripcion_corta="Saco kraft de 3 pliegos con lámina antihumedad.",
         descripcion_tecnica="Papel kraft extensible + film PE intermedio. Apto para alimentos.",
         flujo_operativo=["Envasado de almidón seco", "Cosido", "Paletizado"], stock_minimo=D("40")),
    dict(codigo="PT-ALM-PAP-01", nombre="Almidón Nativo de Papa Andina", cat="almidones", linea="ALMIDON",
         unidad_medida="kg", regla_rotacion="FEFO", zona_wms_default="ZONA-ALM-SECOS", estacion_responsable="ALMIDONES",
         imagen_alt="Polvo blanco ultrafino de almidón de papa junto a saco sellado de 25 kg",
         descripcion_corta="Almidón de alta pureza, gran poder espesante y geles transparentes.",
         descripcion_tecnica="Extracción por vía húmeda, secado a 45–50 °C. Humedad ≤ 12 %, cenizas ≤ 0,5 %.",
         flujo_operativo=["Extracción", "Sedimentación", "Secado PC-2", "Tamizado", "Envasado", "Bodega"],
         parametros_tecnicos={"humedad_max_pct": 12, "cenizas_max_pct": 0.5},
         presentacion="Saco multicapa 25 kg", contenido_neto=D("25"),
         notas_sensoriales="Polvo blanco brillante, inodoro.", usos_recomendados="Espesante, repostería, embutidos.",
         alergenos="Libre de gluten.", precio_venta=D("3.20"), vida_util_dias=730, publicado_tienda=True,
         stock_minimo=D("100")),
    dict(codigo="PT-ALM-YUC-02", nombre="Almidón de Yuca Fermentado (Agrio)", cat="almidones", linea="ALMIDON",
         unidad_medida="kg", regla_rotacion="FEFO", zona_wms_default="ZONA-ALM-SECOS", estacion_responsable="ALMIDONES",
         imagen_alt="Almidón agrio de yuca granulado seco para panificación sin gluten",
         descripcion_corta="Almidón agrio con poder de expansión para pan de yuca.",
         descripcion_tecnica="Sedimentación y fermentación natural en reposo; secado solar o mecánico.",
         flujo_operativo=["Sedimentación", "Fermentación natural", "Secado", "Almacenamiento FEFO"],
         parametros_tecnicos={"humedad_max_pct": 13, "cenizas_max_pct": 0.5}, presentacion="Saco 25 kg",
         contenido_neto=D("25"), notas_sensoriales="Aroma ligeramente ácido.", usos_recomendados="Pan de yuca, pandebono.",
         alergenos="Libre de gluten.", precio_venta=D("3.60"), vida_util_dias=540, publicado_tienda=True),
    dict(codigo="PT-LIC-AGU-01", nombre="Aguardiente Artesanal Andino 40° GL", cat="licores-destilados",
         linea="BEBIDA", unidad_medida="bot", regla_rotacion="FEFO", zona_wms_default="ZONA-LIC-PT",
         estacion_responsable="DESTILACION",
         imagen_alt="Botella de 750 ml con aguardiente cristalino, tapón de madera y etiqueta artesanal UPEC",
         descripcion_corta="Destilado en alambique de cobre, solo el corte de corazón.",
         descripcion_tecnica="Destilación fraccionada de mostos fermentados. 40 % ABV. Metanol controlado en PCC-1.",
         flujo_operativo=["Fermentación", "Destilación (corte de corazón)", "Estabilización", "Envasado serializado"],
         parametros_tecnicos={"requiere_pcc1": True, "tolerancia_abv": 0.5}, graduacion_abv=D("40"),
         presentacion="Botella de vidrio 750 ml", contenido_neto=D("0.750"),
         notas_sensoriales="Cristalino, notas de caña y fruta blanca; final cálido.",
         usos_recomendados="Solo, en canelazo o coctelería.", alergenos="Contiene alcohol. Solo mayores de 18 años.",
         precio_venta=D("14.50"), vida_util_dias=3650, publicado_tienda=True, requiere_mayoria_edad=True,
         stock_minimo=D("24")),
    dict(codigo="PT-LIC-MAC-02", nombre="Licor Macerado de Frutas Andinas 28° GL", cat="licores-destilados",
         linea="BEBIDA", unidad_medida="bot", regla_rotacion="FEFO", zona_wms_default="ZONA-LIC-PT",
         estacion_responsable="DESTILACION", imagen_alt="Botella con licor color rubí de mora y taxo",
         descripcion_corta="Maceración en frío de mora y taxo sobre destilado base.",
         descripcion_tecnica="Destilado base + frutos andinos + jarabe simple. Filtrado abrillantador. 28 % ABV.",
         flujo_operativo=["Maceración", "Ajuste de grado", "Filtrado", "Envasado"],
         parametros_tecnicos={"requiere_pcc1": True, "tolerancia_abv": 0.5}, graduacion_abv=D("28"),
         presentacion="Botella de vidrio 750 ml", contenido_neto=D("0.750"),
         notas_sensoriales="Rubí brillante, frutos rojos y acidez de taxo.", usos_recomendados="Digestivo frío.",
         alergenos="Contiene alcohol. Solo mayores de 18 años.", precio_venta=D("12.00"), vida_util_dias=1095,
         publicado_tienda=True, requiere_mayoria_edad=True),
    dict(codigo="PT-BEB-CER-03", nombre="Cerveza Artesanal Andina 5.5° GL", cat="bebidas-fermentadas",
         linea="BEBIDA", unidad_medida="bot", regla_rotacion="FEFO", zona_wms_default="ZONA-LIC-PT",
         estacion_responsable="FERMENTACION", imagen_alt="Botella ámbar de 330 ml con corona metálica",
         descripcion_corta="Cerveza carbonatada de cereales y tubérculos malteados.",
         descripcion_tecnica="Maceración, cocción con lúpulo, fermentación fría y maduración. 5,5 % ABV.",
         flujo_operativo=["Maceración", "Cocción", "Fermentación fría", "Embotellado", "Maduración"],
         parametros_tecnicos={"tolerancia_abv": 0.3}, graduacion_abv=D("5.5"), presentacion="Botella ámbar 330 ml",
         contenido_neto=D("0.330"), notas_sensoriales="Ámbar, pan tostado, amargor moderado.",
         usos_recomendados="Servir a 6–8 °C.", alergenos="Contiene gluten y alcohol. Solo mayores de 18 años.",
         precio_venta=D("2.80"), vida_util_dias=180, publicado_tienda=True, requiere_mayoria_edad=True),
]

RECETAS = [  # producto, insumo, cantidad por unidad, merma esperada %
    ("PT-ALM-PAP-01", "MP-TUB-001", D("6.0"), D("0")),
    ("PT-ALM-PAP-01", "EMP-SAC-004", D("0.04"), D("2")),
    ("PT-ALM-YUC-02", "MP-TUB-005", D("4.0"), D("0")),
    ("PT-ALM-YUC-02", "EMP-SAC-004", D("0.04"), D("2")),
    ("PT-LIC-AGU-01", "MP-LEV-002", D("0.001"), D("0")),
    ("PT-LIC-AGU-01", "EMP-BOT-003", D("1"), D("1")),
    ("PT-LIC-MAC-02", "EMP-BOT-003", D("1"), D("1")),
]

UBICACIONES = [
    (Zona.REC, 2, 1, 2, 5000, "kg"), (Zona.TANQUES, 1, 1, 3, 3000, "L"), (Zona.DEST, 1, 1, 2, 500, "L"),
    (Zona.SEC, 1, 2, 2, 800, "kg"), (Zona.ALM_SECOS, 3, 3, 4, 1000, "kg"), (Zona.LIC_PT, 2, 4, 3, 240, "bot"),
    (Zona.FRIO, 1, 2, 2, 50, "kg"), (Zona.EMP, 2, 2, 2, 5000, "und"), (Zona.MER, 1, 1, 3, 3000, "kg"),
    (Zona.DESP, 1, 1, 4, 2000, "kg"),
]

EQUIPOS = [  # código, nombre, tipo, estación, zona, capacidad, unidad, dispositivo, límites, capacidad diaria
    ("RAL-01", "Ralladora de tubérculos", "RALLADOR", "RECEPCION", Zona.REC, 500, "kg", "", {}, None),
    ("SED-01", "Sedimentador de lechada", "SEDIMENT", "ALMIDONES", Zona.SEC, 2000, "L", "esp32-sed01",
     {"PH": [5.5, 7.0]}, None),
    ("SEC-01", "Túnel de secado", "SECADOR", "ALMIDONES", Zona.SEC, 400, "kg", "esp32-sec01",
     {"TEMP": [45, 50], "HUM": [0, 12]}, D("60")),
    ("TQ-01", "Tanque fermentador 1", "TANQUE", "FERMENTACION", Zona.TANQUES, 1000, "L", "esp32-tq01",
     {"TEMP": [22, 26], "PH": [3.8, 4.2], "BRIX": [0, 24]}, None),
    ("TQ-02", "Tanque fermentador 2", "TANQUE", "FERMENTACION", Zona.TANQUES, 1000, "L", "esp32-tq02",
     {"TEMP": [22, 26], "PH": [3.8, 4.2], "BRIX": [0, 24]}, None),
    ("TQ-03", "Fermentador frío cerveza", "TANQUE", "FERMENTACION", Zona.TANQUES, 500, "L", "esp32-tq03",
     {"TEMP": [10, 14], "PH": [4.0, 4.6], "BRIX": [0, 16]}, None),
    ("ALB-01", "Alambique fraccionado cobre", "ALAMBIQUE", "DESTILACION", Zona.DEST, 250, "L", "esp32-alb01",
     {"TVAP": [78, 96], "ABV": [0, 85]}, D("30")),
    ("MAC-01", "Tanque de maceración", "MACERADOR", "DESTILACION", Zona.DEST, 300, "L", "esp32-mac01",
     {"TEMP": [4, 12]}, None),
    ("LLE-01", "Llenadora semiautomática", "LLENADORA", "ENVASADO", Zona.LIC_PT, 0, "bot", "", {}, None),
]

USUARIOS = [  # usuario, nombre, apellido, rol, estación, cargo
    ("director", "Director", "de Planta", Rol.ADMIN, "", "Director de Planta"),
    ("op.recepcion", "Ana", "Recepción", Rol.OPERARIO, Estacion.RECEPCION, "Operaria de recepción"),
    ("op.almidones", "Luis", "Almidones", Rol.OPERARIO, Estacion.ALMIDONES, "Operario de extracción"),
    ("op.fermentacion", "María", "Fermentación", Rol.OPERARIO, Estacion.FERMENTACION, "Operaria de fermentación"),
    ("op.destilacion", "Jorge", "Destilación", Rol.OPERARIO, Estacion.DESTILACION, "Maestro destilador"),
    ("op.envasado", "Carla", "Envasado", Rol.OPERARIO, Estacion.ENVASADO, "Operaria de envasado"),
    ("op.almacen", "Pedro", "Almacén", Rol.OPERARIO, Estacion.ALMACEN, "Bodeguero"),
    ("compras", "Rosa", "Compras", Rol.COMPRAS, "", "Responsable de abastecimiento"),
    ("comercial", "Diego", "Comercial", Rol.COMERCIAL, "", "Ejecutivo comercial"),
    ("logistica", "Sofía", "Logística", Rol.LOGISTICA, "", "Responsable de distribución"),
    ("contador", "Mario", "Contador", Rol.CONTADOR, "", "Contador"),
    ("cliente.demo", "Cliente", "Demo", Rol.CLIENTE, "", ""),
]

PROVEEDORES = [  # código, nombre, tipo, unidad UPEC, ciudad, lead time acordado, insumos
    ("PRV-INT-01", "Granja Experimental UPEC", "INTERNO", "Centro experimental agrícola", "Tulcán", 3, ["MP-TUB-001"]),
    ("PRV-INT-02", "Unidad Productiva Agrícola UPEC", "INTERNO", "Carrera de Agropecuaria", "Tulcán", 4, ["MP-TUB-005"]),
    ("PRV-EXT-01", "Asociación de Productores de Papa del Norte", "EXTERNO", "", "San Gabriel", 5, ["MP-TUB-001"]),
    ("PRV-EXT-02", "Insumos Enológicos Andinos", "EXTERNO", "", "Quito", 10, ["MP-LEV-002"]),
    ("PRV-EXT-03", "Vidrios y Envases del Norte", "EXTERNO", "", "Ibarra", 7, ["EMP-BOT-003"]),
    ("PRV-EXT-04", "Papelera Industrial Sierra", "EXTERNO", "", "Quito", 6, ["EMP-SAC-004"]),
]

CLIENTES = [  # código, nombre, tipo, canal, ciudad, identificación, distancia km
    ("CLI-0001", "Panadería El Trigal", "MINORISTA", "DIRECTO", "Tulcán", "0491234567001", D("4.5")),
    ("CLI-0002", "Distribuidora Comercial del Norte", "MAYORISTA", "DISTRIB", "Ibarra", "1091234567001", D("125")),
    ("CLI-0003", "Comedor Universitario UPEC", "INSTIT", "INSTIT", "Tulcán", "0460000000001", D("1.2")),
    ("CLI-0004", "Consumidor tienda en línea", "FINAL", "WEB", "Tulcán", "", D("6")),
]


class Command(BaseCommand):
    help = "Carga maestros de BAKELY y, con --demo, cuatro meses de operación de ejemplo."

    def add_arguments(self, parser):
        parser.add_argument("--demo", action="store_true")
        parser.add_argument("--password", default="Bakely2026!")

    @transaction.atomic
    def handle(self, *args, **opts):
        asegurar_plan_cuentas()
        cats = {}
        for i, (slug, nombre, tipo, linea, icono) in enumerate(CATEGORIAS):
            cats[slug], _ = Categoria.objects.update_or_create(
                slug=slug, defaults=dict(nombre=nombre, tipo=tipo, linea=linea, icono=icono, orden=i))
        for p in PRODUCTOS:
            p = dict(p)
            cat = cats[p.pop("cat")]
            Producto.objects.update_or_create(codigo=p["codigo"], defaults={**p, "categoria": cat})
        for pt, ins, cant, merma in RECETAS:
            RecetaInsumo.objects.update_or_create(producto=Producto.objects.get(codigo=pt),
                                                  insumo=Producto.objects.get(codigo=ins),
                                                  defaults={"cantidad_por_unidad": cant, "merma_esperada_pct": merma})
        for p in Producto.objects.filter(categoria__tipo="PT"):
            traz.gtin13_para(p)
        for codigo, unidades in (("PT-LIC-AGU-01", 12), ("PT-LIC-MAC-02", 12), ("PT-BEB-CER-03", 24)):
            traz.obtener_presentacion(Producto.objects.get(codigo=codigo), unidades)

        for zona, racks, niveles, posiciones, cap, uni in UBICACIONES:
            for r in range(1, racks + 1):
                for n in range(1, niveles + 1):
                    for pos in range(1, posiciones + 1):
                        UbicacionWMS.objects.get_or_create(
                            zona=zona, rack=f"R{r:02}", nivel=f"N{n}", posicion=f"P{pos:02}",
                            defaults=dict(capacidad=cap, unidad_capacidad=uni, temperatura_controlada=zona == Zona.FRIO,
                                          descripcion=dict(Zona.choices)[zona]))
        for cod, nom, tipo, est, zona, cap, uni, dev, lim, cap_dia in EQUIPOS:
            Equipo.objects.update_or_create(codigo=cod, defaults=dict(
                nombre=nom, tipo=tipo, estacion=est, capacidad=cap, unidad_capacidad=uni, dispositivo_iot=dev,
                limites=lim, capacidad_diaria=cap_dia, ubicacion=UbicacionWMS.objects.filter(zona=zona).first()))

        for username, nombre, apellido, rol, est, cargo in USUARIOS:
            u, creado = User.objects.get_or_create(username=username, defaults=dict(
                first_name=nombre, last_name=apellido, email=f"{username}@upec.edu.ec",
                is_staff=rol == Rol.ADMIN, is_superuser=rol == Rol.ADMIN))
            if creado:
                u.set_password(opts["password"])
                u.save()
            PerfilUsuario.objects.update_or_create(usuario=u, defaults=dict(rol=rol, estacion=est, cargo=cargo))

        for cod, nom, tipo, unidad, ciudad, lt, insumos in PROVEEDORES:
            prv, _ = Proveedor.objects.update_or_create(codigo=cod, defaults=dict(
                nombre=nom, tipo=tipo, unidad_upec=unidad, ciudad=ciudad, lead_time_acordado_dias=lt))
            prv.insumos.set(Producto.objects.filter(codigo__in=insumos))
        cedi, _ = Destino.objects.update_or_create(codigo="CEDI-CARCHI-01", defaults=dict(
            nombre="CEDI Carchi", tipo=Destino.Tipo.CEDI, ciudad="Tulcán", distancia_planta_km=D("6.5")))
        for cod, nom, tipo, canal, ciudad, ident, km in CLIENTES:
            cli, _ = Cliente.objects.update_or_create(codigo=cod, defaults=dict(
                nombre=nom, tipo=tipo, canal=canal, ciudad=ciudad, identificacion=ident,
                email=f"{cod.lower()}@ejemplo.ec"))
            Destino.objects.update_or_create(codigo=f"DST-{cod[4:]}", defaults=dict(
                nombre=nom, tipo=Destino.Tipo.CLIENTE, cliente=cli, ciudad=ciudad, distancia_planta_km=km))
        Vehiculo.objects.update_or_create(placa="CAA-1234", defaults=dict(
            descripcion="Camioneta UPEC 1 t", capacidad_kg=1000, propio=True, costo_km=D("0.35")))
        Vehiculo.objects.update_or_create(placa="CBF-5678", defaults=dict(
            descripcion="Camión 3,5 t contratado", capacidad_kg=3500, propio=False,
            transportista="Transportes del Norte", costo_km=D("0.80")))
        self.stdout.write(self.style.SUCCESS(
            f"Maestros: {Producto.objects.count()} productos, {UbicacionWMS.objects.count()} ubicaciones, "
            f"{Proveedor.objects.count()} proveedores, {Cliente.objects.count()} clientes, plan de cuentas. "
            f"Clave inicial: {opts['password']}"))
        if opts["demo"]:
            if OrdenCompra.objects.exists():
                self.stdout.write("La base ya tiene operación; se omite --demo.")
            else:
                Demo(self.stdout).ejecutar()


class Demo:
    """Cuatro ciclos mensuales: compras → producción → ventas → despacho → entrega → contabilidad."""

    def __init__(self, stdout):
        self.out = stdout
        random.seed(7)
        self.U = {u.username: u for u in User.objects.all()}
        self.P = {p.codigo: p for p in Producto.objects.all()}
        self.hoy = timezone.localdate()
        self.inicio = self.hoy - timedelta(days=118)

    def dt(self, dia, hora=9):
        f = self.inicio + timedelta(days=dia)
        return timezone.make_aware(datetime.combine(min(f, self.hoy), time(hora, random.randint(0, 50))))

    def ub(self, zona):
        return UbicacionWMS.objects.filter(zona=zona).order_by("id").first()

    # ------------------------------------------------------------------ compras
    def comprar(self, prov_cod, sku, cantidad, costo, dia, dias_entrega, retraso=0, rechazo=0, inspeccion=None,
                zona=None):
        prv = Proveedor.objects.get(codigo=prov_cod)
        oc = abast.crear_orden_compra(self.U["compras"], proveedor=prv, lineas=[(self.P[sku], cantidad, costo)],
                                      fecha_emision=self.dt(dia).date(),
                                      fecha_entrega_prometida=self.dt(dia + dias_entrega).date(),
                                      origen="Plan mensual de producción")
        abast.aprobar_orden_compra(self.U["compras"], oc)
        rec = abast.recibir_linea(self.U["compras"], oc.detalles.first(), cantidad_recibida=cantidad,
                                  cantidad_rechazada=rechazo, ubicacion=self.ub(zona or self.P[sku].zona_wms_default),
                                  inspeccion=inspeccion or {}, fecha=self.dt(dia + dias_entrega + retraso, 8))
        Lote.objects.filter(pk=rec.lote_id).update(fecha_elaboracion=self.dt(dia + dias_entrega + retraso).date())
        return rec.lote

    # ------------------------------------------------------------------ producción almidón
    def almidon(self, sku_pt, sku_mp, lote_mp, dia, kg_mp, kg_pt, humedad):
        op = prod.crear_orden(self.U["director"], producto=self.P[sku_pt], cantidad_planificada=kg_pt,
                              fecha_planificada=self.dt(dia).date(), equipo=Equipo.objects.get(codigo="SEC-01"),
                              responsable=self.U["op.almidones"])
        prod.consumir_insumo(self.U["op.recepcion"], op, lote=lote_mp, cantidad=kg_mp, fecha=self.dt(dia, 7))
        sacos = Lote.objects.filter(producto=self.P["EMP-SAC-004"], estado="LIBERADO",
                                    existencias__cantidad__gt=0).distinct().first()
        prod.consumir_insumo(self.U["op.almidones"], op, lote=sacos, cantidad=int(kg_pt / 25), fecha=self.dt(dia + 2, 14))
        prod.registrar_etapa(self.U["op.recepcion"], op, estacion="RECEPCION", etapa="Lavado y rallado", control="GEN",
                             variables={"agua_l": float(kg_mp) * 2}, cantidad_entrada=kg_mp, fecha=self.dt(dia, 8))
        lote_pt, _ = prod.registrar_produccion(self.U["op.almidones"], op, cantidad=kg_pt, cerrar=True,
                                               ubicacion=self.ub(Zona.ALM_SECOS), fecha=self.dt(dia + 2, 15),
                                               fecha_elaboracion=self.dt(dia + 2).date(),
                                               cenizas_pct=D("0.31"), certificado_inocuidad=f"UPEC-LAB-{dia:03d}")
        prod.registrar_etapa(self.U["op.almidones"], op, estacion="ALMIDONES", etapa="Secado controlado", control="PC-2",
                             lote=lote_pt, equipo=op.equipo, variables={"temp_secado_c": 47.5, "humedad_final_pct": humedad},
                             cantidad_entrada=kg_mp, cantidad_salida=kg_pt,
                             merma=kg_mp - kg_pt - D("40"), fecha=self.dt(dia + 2, 12),
                             observaciones="Merma: pulpa, fibra y agua de proceso.")
        lote_pt.refresh_from_db()
        prod.liberar_lote(self.U["director"], lote_pt)
        return lote_pt

    # ------------------------------------------------------------------ producción aguardiente
    def aguardiente(self, dia, botellas, metanol=D("38")):
        tq, alb = Equipo.objects.get(codigo="TQ-01"), Equipo.objects.get(codigo="ALB-01")
        op = prod.crear_orden(self.U["director"], producto=self.P["PT-LIC-AGU-01"], cantidad_planificada=botellas + 12,
                              fecha_planificada=self.dt(dia).date(), equipo=tq, responsable=self.U["op.destilacion"])
        lev = Lote.objects.filter(producto=self.P["MP-LEV-002"], existencias__cantidad__gt=0).first()
        bot = Lote.objects.filter(producto=self.P["EMP-BOT-003"], existencias__cantidad__gt=0).first()
        prod.consumir_insumo(self.U["op.fermentacion"], op, lote=lev, cantidad=D("0.05"), fecha=self.dt(dia, 8))
        prod.registrar_etapa(self.U["op.fermentacion"], op, estacion="FERMENTACION", etapa="Inoculación del mosto",
                             control="PC-3", equipo=tq, variables={"brix_inicial": 19.2, "ph": 3.95, "temp_c": 24.1},
                             fecha=self.dt(dia, 9))
        prod.registrar_etapa(self.U["op.destilacion"], op, estacion="DESTILACION", etapa="Destilación fraccionada",
                             control="PCC-1", equipo=alb, fecha=self.dt(dia + 6, 10), corte=dict(
                                 alambique=alb, volumen_carga_l=200, abv_carga=D("9.5"), cabezas_l=D("1.6"),
                                 abv_cabezas=D("78"), corazon_l=D("21.5"), abv_corazon=D("68.5"), colas_l=D("9"),
                                 abv_colas=D("25"), temp_vapor_corte_cabeza_c=D("80.5"),
                                 temp_vapor_corte_cola_c=D("94"), metanol_mg_100ml_aa=metanol,
                                 curva_termica=[[m, round(78 + m * 0.18, 1), round(80 - m * 0.55, 1)]
                                                for m in range(0, 100, 5)]))
        prod.consumir_insumo(self.U["op.envasado"], op, lote=bot, cantidad=botellas, fecha=self.dt(dia + 8, 9))
        mes = self.dt(dia + 8).strftime("%y%m")
        lote, _ = prod.registrar_produccion(self.U["op.envasado"], op, cantidad=botellas, cerrar=True,
                                            ubicacion=self.ub(Zona.LIC_PT), fecha=self.dt(dia + 8, 16),
                                            crear_unidades=True, prefijo_serial=f"AGU-{mes}",
                                            fecha_elaboracion=self.dt(dia + 8).date(), abv_final=D("40.1"),
                                            pcc1_conforme=True, certificado_inocuidad=f"UPEC-LAB-B{dia:03d}")
        lote.lotes_origen.add(*Lote.objects.filter(movimientos__orden=op, movimientos__tipo="CONSUMO").distinct())
        prod.liberar_lote(self.U["director"], lote)
        pres = lote.producto.presentaciones.first()
        traz.armar_empaques(self.U["op.envasado"], lote=lote, presentacion=pres)
        return lote

    # ------------------------------------------------------------------ venta completa
    def vender(self, cli_cod, lineas, dia, entrega_dias=2, km=None, costo=None, a_tiempo=True, vehiculo="CAA-1234",
               facturar=True):
        cli = Cliente.objects.get(codigo=cli_cod)
        destino = cli.destinos.first()
        ped = vtas.crear_pedido(self.U["comercial"], cliente=cli, destino=destino,
                                lineas=[(self.P[s], q) for s, q in lineas],
                                fecha_requerida=self.dt(dia + entrega_dias).date(), prioridad=1 if cli.tipo == "INSTIT" else 2)
        type(ped).objects.filter(pk=ped.pk).update(creado=self.dt(dia, 10))
        vtas.reservar_pedido(self.U["comercial"], ped)
        d = dist.crear_despacho(self.U["logistica"], destino=destino, pedidos=[ped], fecha_programada=self.dt(dia + 1, 8),
                                vehiculo=Vehiculo.objects.get(placa=vehiculo))
        d.detalles.update(pickeado=True)
        dist.confirmar_despacho(self.U["logistica"], d, fecha=self.dt(dia + 1, 9))
        retraso = 0 if a_tiempo else 2
        dist.registrar_entrega(self.U["logistica"], d, resultado="COMPLETO",
                               fecha=self.dt(dia + entrega_dias + retraso, 11), recibido_por=cli.nombre,
                               costo_logistico=costo, distancia_km=km)
        if facturar:
            ped.refresh_from_db()
            vtas.facturar_pedido(self.U["comercial"], ped, fecha=self.dt(dia + entrega_dias + retraso, 12))
        return ped, d

    def ejecutar(self):
        U, P = self.U, self.P
        # Inventario inicial de empaques e insumos (compras del primer día)
        self.comprar("PRV-EXT-04", "EMP-SAC-004", 200, D("0.85"), 0, 6)
        self.comprar("PRV-EXT-03", "EMP-BOT-003", 400, D("0.62"), 0, 7, retraso=3)
        self.comprar("PRV-EXT-02", "MP-LEV-002", D("2"), D("38.00"), 0, 10)

        stock_agu = []
        for mes in range(4):
            base = mes * 28 + 8
            humedad_mp = 84 if mes == 2 else 78.5
            proveedor = "PRV-EXT-01" if mes % 2 else "PRV-INT-01"
            lote_papa = self.comprar(proveedor, "MP-TUB-001", 1600, D("0.32") if proveedor == "PRV-INT-01" else D("0.36"),
                                     base, 3 if proveedor == "PRV-INT-01" else 5, retraso=2 if mes == 1 else 0,
                                     rechazo=40 if mes == 3 else 0,
                                     inspeccion={"humedad_pct": humedad_mp, "impurezas_pct": 1.8, "materia_seca_pct": 21})
            if lote_papa.estado == "CUARENTENA":
                prod.liberar_lote(U["director"], lote_papa, forzar=True,
                                  motivo="Humedad alta compensada con mayor tiempo de secado (decisión de dirección).")
            kg = min(lote_papa.stock_actual, D("1500"))
            self.almidon("PT-ALM-PAP-01", "MP-TUB-001", lote_papa, base + 5, kg, D("250"), D("11.4") if mes != 1 else D("11.8"))
            if mes in (0, 2):
                stock_agu.append(self.aguardiente(base + 2, 48))
            if mes == 1:
                lote_yuca = self.comprar("PRV-INT-02", "MP-TUB-005", 600, D("0.28"), base, 4,
                                         inspeccion={"humedad_pct": 65, "impurezas_pct": 1.2, "materia_seca_pct": 33})
                self.almidon("PT-ALM-YUC-02", "MP-TUB-005", lote_yuca, base + 6, D("600"), D("150"), D("12.4"))

            # ventas del mes
            v0 = base + 9
            self.vender("CLI-0001", [("PT-ALM-PAP-01", 50)], v0, km=D("9"), costo=D("6.00"))
            self.vender("CLI-0003", [("PT-ALM-PAP-01", 25)], v0 + 3, km=D("2.4"), costo=D("3.00"), a_tiempo=mes != 2)
            if mes >= 1:
                self.vender("CLI-0002", [("PT-ALM-PAP-01", 100)] + ([("PT-LIC-AGU-01", 12)] if stock_agu else []),
                            v0 + 5, entrega_dias=3, km=D("250"), costo=D("85.00"), vehiculo="CBF-5678",
                            a_tiempo=mes != 3)
                self.vender("CLI-0004", [("PT-LIC-AGU-01", 2)], v0 + 6, km=D("12"), costo=D("4.50"))
            if mes == 1:
                self.vender("CLI-0002", [("PT-ALM-YUC-02", 100)], v0 + 10, entrega_dias=3, km=D("250"),
                            costo=D("80.00"), vehiculo="CBF-5678")

        # Traslado al CEDI con cajas ITF-14 escaneadas en el andén
        agu = stock_agu[-1]
        cedi = Destino.objects.get(codigo="CEDI-CARCHI-01")
        pap = Lote.objects.filter(producto=P["PT-ALM-PAP-01"], estado="LIBERADO").order_by("fecha_caducidad").first()
        d = dist.crear_despacho(U["logistica"], destino=cedi, fecha_programada=self.dt(104, 8),
                                lineas=[(pap, pap.existencias.first().ubicacion, D("50")),
                                        (agu, agu.existencias.first().ubicacion, D("12"))],
                                vehiculo=Vehiculo.objects.get(placa="CAA-1234"), guia_remision="001-001-000245")
        traz.registrar_escaneo_carga(U["logistica"], d, agu.producto.presentaciones.first().gtin14)
        d.detalles.update(pickeado=True)
        dist.confirmar_despacho(U["logistica"], d, fecha=self.dt(104, 9))
        dist.registrar_entrega(U["logistica"], d, resultado="COMPLETO", fecha=self.dt(104, 11), recibido_por="CEDI Carchi",
                               costo_logistico=D("4.00"), distancia_km=D("13"))

        # Ruta del día con dos despachos pendientes (sin salir todavía)
        p1 = vtas.crear_pedido(U["comercial"], cliente=Cliente.objects.get(codigo="CLI-0001"),
                               destino=Destino.objects.get(codigo="DST-0001"), lineas=[(P["PT-ALM-PAP-01"], 50)],
                               fecha_requerida=self.hoy + timedelta(days=2))
        p2 = vtas.crear_pedido(U["comercial"], cliente=Cliente.objects.get(codigo="CLI-0003"),
                               destino=Destino.objects.get(codigo="DST-0003"), lineas=[(P["PT-ALM-PAP-01"], 25)],
                               fecha_requerida=self.hoy + timedelta(days=1), prioridad=1)
        despachos = []
        for p in (p1, p2):
            vtas.reservar_pedido(U["comercial"], p)
            despachos.append(dist.crear_despacho(U["logistica"], destino=p.destino, pedidos=[p],
                                                 fecha_programada=timezone.now() + timedelta(days=1), prioridad=p.prioridad))
        dist.crear_ruta(U["logistica"], despachos=despachos, vehiculo=Vehiculo.objects.get(placa="CAA-1234"),
                        km_inicio=D("48210"))
        # Pedido web pendiente sin reservar
        vtas.crear_pedido(None, cliente=Cliente.objects.get(codigo="CLI-0004"), lineas=[(P["PT-LIC-AGU-01"], 1)],
                          declara_mayor_edad=True, desde_tienda=True)

        # Reclamo con devolución (botella rota en el transporte)
        ped = Cliente.objects.get(codigo="CLI-0002").pedidos.filter(detalles__producto=P["PT-LIC-AGU-01"]).first()
        rcl = vtas.registrar_reclamo(U["comercial"], tipo=Reclamo.Tipo.DEVOLUCION, pedido=ped, lote=stock_agu[0],
                                     cantidad_devuelta=1, descripcion="Una botella llegó con el sello roto.")
        vtas.procesar_devolucion(U["comercial"], rcl, nota_credito=True, resolucion="Nota de crédito emitida.",
                                 fecha=self.dt(80, 15))

        # Conteos cíclicos; uno con diferencia, ajustado por la dirección
        for i, ex in enumerate(Lote.objects.filter(existencias__cantidad__gt=0).distinct()[:6]):
            e = ex.existencias.filter(cantidad__gt=0).first()
            fisico = e.cantidad - (2 if i == 1 else 0)
            c = inv.registrar_conteo(U["op.almacen"], lote=ex, ubicacion=e.ubicacion, cantidad_fisica=fisico,
                                     fecha=self.dt(110 + i))
            if i == 1:
                inv.ajustar_por_conteo(U["director"], c)

        # Necesidades pendientes y producción planificada
        prod.crear_orden(U["director"], producto=P["PT-BEB-CER-03"], cantidad_planificada=400,
                         equipo=Equipo.objects.get(codigo="TQ-03"), responsable=U["op.fermentacion"],
                         fecha_planificada=self.hoy + timedelta(days=3))
        prod.crear_orden(U["director"], producto=P["PT-ALM-PAP-01"], cantidad_planificada=300,
                         equipo=Equipo.objects.get(codigo="SEC-01"), fecha_planificada=self.hoy + timedelta(days=5))
        abast.crear_orden_compra(U["compras"], proveedor=Proveedor.objects.get(codigo="PRV-INT-01"),
                                 lineas=[(P["MP-TUB-001"], 1800, D("0.32"))],
                                 fecha_entrega_prometida=self.hoy + timedelta(days=3),
                                 origen="Necesidad detectada: orden de almidón planificada")

        self._lecturas_simuladas()
        self.out.write("Demo: 4 meses de compras, producción, ventas, despachos, contabilidad y trazabilidad.")

    def _lecturas_simuladas(self):
        """Serie de 12 h para el tablero. Origen SIMULADO: no provienen de sensores físicos."""
        Equipo.objects.filter(codigo__in=["TQ-01", "TQ-03", "ALB-01", "SEC-01"]).update(estado="OPERANDO")
        Equipo.objects.filter(codigo="TQ-03").update(nivel_actual=430)
        Equipo.objects.filter(codigo="TQ-01").update(nivel_actual=820)
        ahora = timezone.now()
        perfiles = {"TQ-01": {"TEMP": (24, .8), "PH": (4.0, .08), "BRIX": (9, 3)},
                    "TQ-03": {"TEMP": (12, .7), "PH": (4.3, .1), "BRIX": (8, 2)},
                    "ALB-01": {"TVAP": (88, 5), "ABV": (62, 10)}, "SEC-01": {"TEMP": (47.5, 1.2), "HUM": (11, 1)}}
        nuevas = []
        for cod, vars_ in perfiles.items():
            eq = Equipo.objects.get(codigo=cod)
            for k in range(72):
                ts = ahora - timedelta(minutes=10 * (72 - k))
                for var, (media, sd) in vars_.items():
                    val = max(1.0, media + 10 - k * 0.14 + random.gauss(0, .2)) if var == "BRIX" \
                        else random.gauss(media, sd / 2)
                    val = round(val, 3)
                    nuevas.append(LecturaIoT(equipo=eq, variable=var, valor=Decimal(str(val)),
                                             dispositivo=eq.dispositivo_iot, timestamp=ts, origen="SIMULADO",
                                             fuera_de_rango=eq.fuera_de_rango(var, val)))
        LecturaIoT.objects.bulk_create(nuevas)
        procesar_lectura_iot(dispositivo="esp32-tq03", variable="TEMP", valor=15.2, origen="SIMULADO")
