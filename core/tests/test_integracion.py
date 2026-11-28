"""Pantallas por rol, exportaciones, IoT (HTTP/MQTT/simulador) y migración v1 → v2 sin pérdida de datos."""
import io
import json

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.urls import reverse

from core.management.commands.mqtt_bridge import procesar_mensaje
from core.models import (
    CuentaContable, Despacho, EmpaqueLogistico, Equipo, LecturaIoT, Lote, OrdenCompra, OrdenProduccion, Pedido,
    Proveedor, Reclamo, Ruta, Cliente,
)

from .base import ConDemo


class Pantallas(ConDemo):
    """Recorre todas las pantallas con cada rol: ninguna puede fallar (500); las ajenas devuelven 403."""

    def urls(self):
        lote = Lote.objects.filter(empaques__isnull=False).first()
        caja = EmpaqueLogistico.objects.first()
        traza = reverse("core:trazabilidad_interna") + "?codigo="
        return [
            reverse("core:planta_dashboard"), reverse("core:ordenes"), OrdenProduccion.objects.first().get_absolute_url(),
            lote.get_absolute_url(), Lote.objects.filter(tipo="MP").first().get_absolute_url(),
            reverse("core:abastecimiento"), OrdenCompra.objects.first().get_absolute_url(),
            reverse("core:proveedor_detalle", args=[Proveedor.objects.first().pk]), reverse("core:inventarios"),
            reverse("core:wms"), reverse("core:distribucion"), Despacho.objects.first().get_absolute_url(),
            reverse("core:ruta_detalle", args=[Ruta.objects.first().pk]), reverse("core:ventas"),
            Pedido.objects.first().get_absolute_url(), reverse("core:cliente_detalle", args=[Cliente.objects.first().pk]),
            reverse("core:reclamo_nuevo"), reverse("core:reclamo_detalle", args=[Reclamo.objects.first().pk]),
            reverse("core:usuarios"), reverse("core:usuario_nuevo"),
            reverse("core:contabilidad"),
            reverse("core:libro_mayor", args=[CuentaContable.objects.filter(acepta_movimiento=True).first().codigo]),
            reverse("core:trazabilidad_interna"), traza + lote.codigo, traza + caja.itf14, traza + caja.codigo,
            traza + "17860000000087", traza + "nada", reverse("core:analitica"), reverse("core:reportes"),
            reverse("core:landing"), reverse("core:catalogo"), reverse("core:carrito"), reverse("core:trazabilidad"),
            reverse("core:trazabilidad_detalle", args=[lote.qr_token]),
        ]

    def test_ninguna_pantalla_falla_para_ningun_rol(self):
        urls = self.urls()
        for usuario in [None, "director", "op.destilacion", "op.almacen", "compras", "comercial", "logistica",
                        "contador", "cliente.demo"]:
            self.client.logout()
            if usuario:
                self.client.force_login(self.U[usuario])
            for u in urls:
                with self.subTest(usuario=usuario, url=u):
                    self.assertIn(self.client.get(u).status_code, (200, 302, 403))

    def test_director_ve_todo(self):
        self.client.force_login(self.U["director"])
        for u in self.urls():
            with self.subTest(url=u):
                self.assertEqual(self.client.get(u).status_code, 200)

    def test_analitica_muestra_sin_dato_con_motivo(self):
        self.client.force_login(self.U["director"])
        r = self.client.get(reverse("core:analitica") + "?desde=2001-01-01&hasta=2001-01-31")
        self.assertContains(r, "Sin dato")
        self.assertContains(r, "Sin GPS")

    def test_candados_por_estacion_en_orden(self):
        o = OrdenProduccion.objects.filter(producto__linea="BEBIDA").first()
        self.client.force_login(self.U["op.almidones"])
        r = self.client.get(o.get_absolute_url())
        self.assertContains(r, "zona-bloqueada")


class AccionesPorPantalla(ConDemo):
    def test_movimiento_wms_y_escaneo(self):
        self.client.force_login(self.U["op.almacen"])
        lote = Lote.objects.filter(producto__codigo="PT-ALM-PAP-01", existencias__cantidad__gt=20).distinct().first()
        ex = lote.existencias.filter(cantidad__gt=20).first()
        from core.models import UbicacionWMS
        destino = UbicacionWMS.objects.filter(zona=ex.ubicacion.zona).exclude(pk=ex.ubicacion.pk).first()
        r = self.client.post(reverse("core:wms_movimiento"), {"tipo": "TRANSF", "lote": lote.pk,
                                                              "ubicacion_origen": ex.ubicacion.pk,
                                                              "ubicacion_destino": destino.pk, "cantidad": "5"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(lote.existencias.get(ubicacion=destino).cantidad, 5)

    def test_reclamo_desde_pantalla(self):
        self.client.force_login(self.U["comercial"])
        p = Pedido.objects.filter(cliente__isnull=False, estado="ENTREG").first()
        r = self.client.post(reverse("core:reclamo_nuevo"), {"tipo": "RECLAMO", "pedido": p.pk, "cliente": p.cliente.pk,
                                                             "descripcion": "Sabor extraño", "cantidad_devuelta": "0"})
        self.assertEqual(r.status_code, 302, r.content[:400])
        self.assertTrue(Reclamo.objects.filter(descripcion="Sabor extraño").exists())


class Exportaciones(ConDemo):
    def setUp(self):
        self.client.force_login(self.U["director"])

    def test_pdf_excel_csv_json(self):
        lote = Lote.objects.filter(tipo="PT", orden__isnull=False).first()
        d = Despacho.objects.filter(destino__tipo="CEDI").first()
        casos = [
            (reverse("core:exportar_ebr", args=[lote.codigo]), b"%PDF"),
            (reverse("core:exportar_kardex", args=["pdf"]), b"%PDF"),
            (reverse("core:exportar_kardex", args=["xlsx"]), b"PK"),
            (reverse("core:exportar_auditoria", args=["xlsx"]), b"PK"),
            (reverse("core:exportar_auditoria", args=["csv"]), None),
            (reverse("core:exportar_manifiesto", args=[d.pk, "pdf"]), b"%PDF"),
            (reverse("core:exportar_manifiesto", args=[d.pk, "json"]), b"{"),
            (reverse("core:exportar_analitica"), b"PK"),
            (reverse("core:exportar_libro_diario"), b"PK"),
        ]
        for url, firma in casos:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                cuerpo = b"".join(r.streaming_content) if r.streaming else r.content
                if firma:
                    self.assertTrue(cuerpo.lstrip().startswith(firma), cuerpo[:20])
                else:
                    self.assertIn("Módulo", cuerpo.decode("utf-8-sig").splitlines()[0])

    def test_auditoria_solo_con_permiso(self):
        self.client.force_login(self.U["op.almacen"])
        self.assertEqual(self.client.get(reverse("core:exportar_auditoria", args=["xlsx"])).status_code, 403)

    def test_manifiesto_json_es_el_contrato(self):
        d = Despacho.objects.filter(destino__tipo="CEDI").first()
        datos = json.loads(self.client.get(reverse("core:exportar_manifiesto", args=[d.pk, "json"])).content)
        self.assertEqual(datos["despacho"]["codigo"], d.codigo)


class IoT(ConDemo):
    def test_simulador_marca_origen_simulado(self):
        antes = LecturaIoT.objects.filter(origen="SIMULADO").count()
        call_command("simular_iot", "--rondas", "2", "--fuera", "0.5", "--semilla", "1", stdout=io.StringIO())
        nuevas = LecturaIoT.objects.filter(origen="SIMULADO").count() - antes
        esperadas = 2 * sum(len(e.limites) for e in Equipo.objects.exclude(limites={}))
        self.assertEqual(nuevas, esperadas)

    def test_puente_mqtt_procesa_mensajes(self):
        l = procesar_mensaje("upec/bakely/esp32-tq01/temperatura", b"24.6")
        self.assertEqual((l.equipo.codigo, l.variable, l.origen), ("TQ-01", "TEMP", "DISPOSITIVO"))
        l = procesar_mensaje("upec/bakely/esp32-tq01/ph", b'{"valor": 4.9, "ts": "2026-01-01T10:00:00Z"}')
        self.assertTrue(l.fuera_de_rango)
        from django.core.exceptions import ValidationError
        for topico, carga in (("upec/bakely/desconocido/ph", b"4"), ("upec/bakely/esp32-tq01/ph", b"abc"),
                              ("upec/bakely/esp32-tq01/xyz", b"1"), ("upec/bakely/esp32-tq01/ph", b"40")):
            with self.subTest(topico=topico, carga=carga), self.assertRaises(ValidationError):
                procesar_mensaje(topico, carga)

    def test_ningun_equipo_se_declara_verificado_por_defecto(self):
        self.assertFalse(Equipo.objects.filter(sensor_verificado=True).exists())


class MigracionV1aV2(TransactionTestCase):
    """Los pedidos de la tienda v1 (cliente = usuario web) conservan su usuario en v2 (usuario_web)."""

    def test_pedido_v1_conserva_usuario(self):
        ex = MigrationExecutor(connection)
        ex.migrate([("core", "0001_initial")])
        apps_v1 = ex.loader.project_state([("core", "0001_initial")]).apps
        User = apps_v1.get_model("auth", "User")
        PedidoV1 = apps_v1.get_model("core", "Pedido")
        u = User.objects.create(username="web1")
        p = PedidoV1.objects.create(codigo="PED-V1-1", nombre="Ana", email="ana@x.ec", cliente=u)
        ex = MigrationExecutor(connection)
        ex.loader.build_graph()
        ex.migrate([("core", "0002_erp_modular")])
        apps_v2 = ex.loader.project_state([("core", "0002_erp_modular")]).apps
        p2 = apps_v2.get_model("core", "Pedido").objects.get(pk=p.pk)
        self.assertEqual(p2.usuario_web_id, u.pk)
        self.assertIsNone(p2.cliente_id)
