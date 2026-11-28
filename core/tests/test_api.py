"""API REST: autenticación, permisos por módulo y nivel, flujos por servicio, búsqueda de códigos, KPIs e integraciones."""
from datetime import timedelta

from django.test import override_settings
from django.conf import settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Despacho, Equipo, LecturaIoT, Lote, OrdenCompra, Proveedor, RegistroAuditoria

from .base import ConDemo


class API(ConDemo):
    def cliente(self, usuario=None):
        c = APIClient()
        if usuario:
            c.force_authenticate(self.U[usuario])
        return c

    def test_token_y_anonimo(self):
        r = APIClient().post("/api/token/", {"username": "compras", "password": "Bakely2026!"})
        self.assertIn("token", r.json())
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION="Token " + r.json()["token"])
        self.assertEqual(c.get("/api/abastecimiento/ordenes-compra/").status_code, 200)
        self.assertIn(APIClient().get("/api/abastecimiento/ordenes-compra/").status_code, (401, 403))

    def test_lectura_por_modulo_segun_rol(self):
        casos = [("contador", "/api/contabilidad/asientos/", 200), ("op.almacen", "/api/contabilidad/asientos/", 403),
                 ("comercial", "/api/abastecimiento/ordenes-compra/", 403), ("compras", "/api/abastecimiento/proveedores/", 200),
                 ("logistica", "/api/distribucion/despachos/", 200), ("contador", "/api/talento/auditoria/", 200),
                 ("op.almacen", "/api/talento/auditoria/", 403), ("cliente.demo", "/api/inventarios/existencias/", 403)]
        for usuario, ruta, codigo in casos:
            with self.subTest(usuario=usuario, ruta=ruta):
                self.assertEqual(self.cliente(usuario).get(ruta).status_code, codigo)

    def test_flujo_compra_por_api_con_niveles(self):
        prv = Proveedor.objects.get(codigo="PRV-INT-01")
        datos = {"proveedor": prv.pk, "fecha_entrega_prometida": str(timezone.localdate() + timedelta(days=3)),
                 "lineas": [{"producto": self.P["MP-TUB-001"].pk, "cantidad": "500", "costo_unitario": "0.33"}]}
        self.assertEqual(self.cliente("contador").post("/api/abastecimiento/ordenes-compra/", datos, format="json")
                         .status_code, 403)
        r = self.cliente("compras").post("/api/abastecimiento/ordenes-compra/", datos, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        oc = OrdenCompra.objects.get(pk=r.json()["id"])
        self.assertEqual(self.cliente("compras").post(f"/api/abastecimiento/ordenes-compra/{oc.pk}/aprobar/").status_code, 200)
        linea = oc.detalles.first()
        from core.models import UbicacionWMS
        rec = {"linea": linea.pk, "cantidad_recibida": "500", "cantidad_rechazada": "0",
               "ubicacion": UbicacionWMS.objects.filter(zona="ZONA-REC").first().pk,
               "inspeccion": {"humedad_pct": 78, "impurezas_pct": 1, "materia_seca_pct": 22}}
        r = self.cliente("compras").post(f"/api/abastecimiento/ordenes-compra/{oc.pk}/recibir/", rec, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        from core.models import RecepcionCompra
        self.assertEqual(RecepcionCompra.objects.get(pk=r.json()["id"]).lote.estado, "LIBERADO")

    def test_errores_de_negocio_vuelven_como_400(self):
        lote = Lote.objects.filter(tipo="PT", estado="LIBERADO").first()
        r = self.cliente("comercial").post("/api/ventas/pedidos/", {
            "cliente": 1, "lineas": [{"producto": lote.producto.codigo, "cantidad": 999999}]}, format="json")
        self.assertEqual(r.status_code, 201)
        r = self.cliente("comercial").post(f"/api/ventas/pedidos/{r.json()['id']}/reservar/")
        self.assertEqual(r.status_code, 400)
        self.assertIn("insuficiente", str(r.content.decode()).lower())

    def test_lote_y_trazabilidad_y_codigos(self):
        lote = Lote.objects.filter(empaques__isnull=False).order_by("codigo").first()
        c = self.cliente("director")
        self.assertEqual(c.get(f"/api/produccion/lotes/{lote.codigo}/").json()["codigo"], lote.codigo)
        t = c.get(f"/api/produccion/lotes/{lote.codigo}/trazabilidad/").json()
        self.assertIn("atras", t)
        self.assertIn("adelante", t)
        caja = lote.empaques.first()
        r = c.get("/api/codigos/", {"codigo": caja.itf14}).json()
        self.assertEqual(r["tipo"], "itf14")
        self.assertEqual(c.get("/api/codigos/", {"codigo": "17860000000087"}).json()["tipo"], None)
        pub = APIClient().get("/api/trazabilidad/buscar/", {"codigo": str(lote.qr_token)})
        self.assertEqual(pub.status_code, 200)
        self.assertNotIn("costo", str(pub.json()))

    def test_lectura_manual_y_auditoria(self):
        c = self.cliente("op.fermentacion")
        r = c.post("/api/produccion/lecturas/", {"equipo": "TQ-01", "variable": "ph", "valor": "3.95"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(LecturaIoT.objects.get(pk=r.json()["id"]).origen, "MANUAL")
        r = self.cliente("op.almacen").post("/api/produccion/lecturas/", {"equipo": "TQ-01", "variable": "ph",
                                                                         "valor": "3.95"}, format="json")
        self.assertEqual(r.status_code, 403)
        self.assertTrue(RegistroAuditoria.objects.filter(accion="DENEGADO", username="op.almacen").exists())

    def test_analitica(self):
        r = self.cliente("contador").get("/api/analitica/")
        self.assertEqual(r.status_code, 200)
        datos = r.json()
        self.assertIn("CONTA", datos)
        for ind in datos["CONTA"]:
            self.assertIn("disponible", ind)
            if not ind["disponible"]:
                self.assertTrue(ind["motivo"])
        self.assertEqual(self.cliente("op.almacen").get("/api/analitica/CONTA/").status_code, 403)
        self.assertEqual(self.cliente("director").get("/api/analitica/XYZ/").status_code, 404)

    def test_reportes_contables(self):
        r = self.cliente("contador").get("/api/contabilidad/reportes/").json()
        self.assertTrue(r["balance"]["cuadra"])

    def test_iot_con_clave_de_dispositivo(self):
        url = "/api/iot/lecturas/"
        lecturas = [{"dispositivo": "esp32-tq01", "variable": "TEMP", "valor": "24.5"},
                    {"dispositivo": "esp32-tq01", "variable": "PH", "valor": "99"}]
        self.assertEqual(APIClient().post(url, lecturas, format="json").status_code, 403)
        c = APIClient()
        c.credentials(HTTP_X_DEVICE_KEY=settings.BAKELY["IOT_DEVICE_KEY"])
        r = c.post(url, lecturas, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(len(r.json()["guardadas"]), 1)
        self.assertEqual(len(r.json()["errores"]), 1)  # pH 99 no es físicamente posible
        self.assertEqual(LecturaIoT.objects.get(pk=r.json()["guardadas"][0]["id"]).origen, "DISPOSITIVO")

    def test_contrato_cedi_y_confirmacion(self):
        d = Despacho.objects.filter(destino__tipo="CEDI").first()
        contrato = self.cliente("logistica").get(f"/api/distribucion/despachos/{d.pk}/contrato/").json()
        self.assertEqual(contrato["tipo_mensaje"], "despacho_planta_hacia_cedi")
        self.assertEqual(contrato["version_contrato"], "2.0.0")
        for item in contrato["items"]:
            for campo in ("lote", "sku", "gtin13", "cantidad", "fecha_caducidad", "trazabilidad_url"):
                self.assertIn(campo, item)
        self.assertGreaterEqual(contrato["totales"]["cajas"], 1)  # caja ITF-14 escaneada en el andén
        # compatibilidad v1
        self.assertEqual(self.cliente("logistica").get(f"/api/cedi/despachos/{d.pk}/contrato/").status_code, 200)
        with override_settings(BAKELY={**settings.BAKELY, "CEDI_API_TOKEN": "secreto"}):
            sin = APIClient().post("/api/cedi/confirmacion/", {}, format="json")
            self.assertEqual(sin.status_code, 403)
            c = APIClient()
            c.credentials(HTTP_AUTHORIZATION="Bearer secreto")
            r = c.post("/api/cedi/confirmacion/", {"codigo_despacho": d.codigo,
                                                   "recibido_en": timezone.now().isoformat()}, format="json")
            self.assertEqual(r.status_code, 200, r.content)
        d.refresh_from_db()
        self.assertEqual(d.estado, "CONFIRMADO")

    def test_catalogo_publico_sin_costos(self):
        r = APIClient().get("/api/catalogo/")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("costo", str(r.json()))
