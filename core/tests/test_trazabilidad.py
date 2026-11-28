"""Componente transversal: GS1 (GTIN-13/14), ITF-14, QR, resolución de códigos y trazabilidad atrás/adelante."""
import re
from decimal import Decimal as D

from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import (
    Destino, EmpaqueLogistico, Lote, PresentacionLogistica, UnidadSerializada, digito_control_gs1, validar_gtin14,
)
from core.services import distribucion as dist, etiquetas, trazabilidad as traz

from .base import ConDemo, ConMaestros

PATRONES_I2OF5 = {"00110": 0, "10001": 1, "01001": 2, "11000": 3, "00101": 4,
                  "10100": 5, "01100": 6, "00011": 7, "10010": 8, "01010": 9}


def decodificar_itf(drawing):
    """Lee las barras que genera reportlab y decodifica I2of5 (inicio 0000, pares de dígitos, fin 100)."""
    widget = drawing.contents[1].contents[0]
    barras = []

    def recorrer(g):
        for c in getattr(g, "contents", []):
            if type(c).__name__ == "Rect":
                barras.append((c.x, c.width))
            recorrer(c)
    recorrer(widget.draw())
    barras = sorted(b for b in barras if b[1] < 20)  # descarta el fondo
    elementos = []
    for i, (x, w) in enumerate(barras):
        elementos.append(w)
        if i + 1 < len(barras):
            elementos.append(barras[i + 1][0] - x - w)
    angosto = min(elementos)
    bits = "".join("1" if e > angosto * 1.8 else "0" for e in elementos)
    assert bits.startswith("0000") and bits.endswith("100"), bits
    cuerpo, digitos = bits[4:-3], ""
    for k in range(0, len(cuerpo), 10):
        bloque = cuerpo[k:k + 10]
        digitos += f"{PATRONES_I2OF5[bloque[0::2]]}{PATRONES_I2OF5[bloque[1::2]]}"
    return digitos, max(elementos) / angosto


class GS1(ConMaestros):
    def test_digito_de_control_mod10(self):
        self.assertEqual(digito_control_gs1("786000000008"), 9)  # GTIN-13 7860000000089
        self.assertEqual(digito_control_gs1("1786000000008"), 6)  # GTIN-14 17860000000086
        self.assertEqual(digito_control_gs1("629104150021"), 3)  # ejemplo público GS1: 6291041500213

    def test_gtin13_y_gtin14_validos(self):
        p = self.P["PT-LIC-AGU-01"]
        p.refresh_from_db()
        self.assertEqual(len(p.gtin13), 13)
        self.assertTrue(p.gtin13.startswith("7860000"))
        pres = p.presentaciones.get(indicador=1)
        self.assertEqual(pres.gtin14, traz.gtin14_desde(p.gtin13, 1))
        validar_gtin14(pres.gtin14)
        self.assertTrue(traz.es_itf14_valido(pres.gtin14))

    def test_itf14_invalido_se_rechaza(self):
        self.assertFalse(traz.es_itf14_valido("17860000000087"))
        self.assertFalse(traz.es_itf14_valido("1786000000008"))
        with self.assertRaises(ValidationError):
            validar_gtin14("17860000000087")
        with self.assertRaises(ValidationError):
            traz.gtin14_desde("7860000000086", 9)

    def test_simbolo_itf14_codifica_el_gtin(self):
        for codigo in ("17860000000086", "27860000000083", "17860000000154"):
            with self.subTest(codigo=codigo):
                digitos, ratio = decodificar_itf(etiquetas._itf14_drawing(codigo, 260))
                self.assertEqual(digitos, codigo)
                self.assertAlmostEqual(ratio, 2.5, places=1)

    def test_svg_de_codigos(self):
        svg = etiquetas.itf14_svg("17860000000086")
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("1 78 60000 00008 6", svg)
        self.assertTrue(etiquetas.qr_svg("https://ejemplo/traza/x").startswith("<svg"))
        # varios SVG en una página no deben compartir el id del recorte
        self.assertNotEqual(re.findall(r'id="(clip[^"]*)"', etiquetas.qr_svg("a")),
                            re.findall(r'id="(clip[^"]*)"', svg))


class TrazabilidadDemo(ConDemo):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # primer lote de aguardiente: vendido a clientes, trasladado y con un reclamo
        cls.agu = Lote.objects.filter(producto__codigo="PT-LIC-AGU-01", empaques__isnull=False).distinct().order_by("codigo").first()
        cls.alm = Lote.objects.filter(producto__codigo="PT-ALM-PAP-01", lotes_origen__isnull=False).first()

    def test_armado_de_cajas(self):
        cajas = self.agu.empaques.all()
        self.assertEqual(cajas.count(), 4)  # 48 botellas / 12
        c = cajas.first()
        self.assertEqual(c.itf14, c.presentacion.gtin14)
        self.assertEqual(c.unidades_serializadas.count(), 12)

    def test_resolver_cualquier_codigo(self):
        caja = self.agu.empaques.first()
        unidad = UnidadSerializada.objects.filter(lote=self.agu).first()
        casos = [(str(self.agu.qr_token), "lote"), (f"https://bakely/trazabilidad/{self.agu.qr_token}/", "lote"),
                 (caja.itf14, "itf14"), (caja.codigo, "empaque"), (unidad.serial, "unidad"),
                 (self.agu.codigo, "lote"), (self.agu.producto.gtin13, "gtin13")]
        for codigo, tipo in casos:
            with self.subTest(codigo=codigo):
                r = traz.resolver_codigo(codigo)
                self.assertEqual(r["tipo"], tipo)
                if tipo in ("lote", "empaque", "unidad"):
                    self.assertEqual(r["lote"], self.agu)
        r = traz.resolver_codigo("17860000000087")
        self.assertIsNone(r["tipo"])
        self.assertIn("control", r["error"])
        self.assertIsNone(traz.resolver_codigo("NO-EXISTE")["tipo"])

    def test_trazabilidad_hacia_atras(self):
        nodo = traz.trazabilidad_atras(self.alm)
        self.assertIsNotNone(nodo["orden"])
        papas = [n for n in nodo["insumos"] if n["lote"].producto.codigo == "MP-TUB-001"]
        self.assertTrue(papas)
        self.assertIsNotNone(papas[0]["proveedor"])
        self.assertIsNotNone(papas[0]["orden_compra"])
        self.assertTrue(any(r.control == "PC-2" for r in nodo["pcc"]))

    def test_trazabilidad_hacia_adelante(self):
        ad = traz.trazabilidad_adelante(self.agu)
        self.assertGreaterEqual(len(ad["despachos"]), 3)
        self.assertIn("Distribuidora Comercial del Norte", [c.nombre for c in ad["clientes"]])
        self.assertTrue(ad["reclamos"])
        self.assertTrue(ad["ventas"])
        # el último lote se trasladó al CEDI
        ultimo = Lote.objects.filter(producto__codigo="PT-LIC-AGU-01").order_by("codigo").last()
        self.assertTrue(any(d.es_a_cedi for d in traz.trazabilidad_adelante(ultimo)["despachos"]))

    def test_escaneo_de_carga_valida_lote_del_despacho(self):
        cedi = Destino.objects.get(codigo="CEDI-CARCHI-01")
        otro = Lote.objects.filter(producto__codigo="PT-ALM-PAP-01", estado="LIBERADO",
                                   existencias__cantidad__gt=10).distinct().first()
        d = dist.crear_despacho(self.U["logistica"], destino=cedi, fecha_programada=otro.creado,
                                lineas=[(otro, otro.existencias.filter(cantidad__gt=10).first().ubicacion, D("10"))])
        caja = EmpaqueLogistico.objects.filter(despacho__isnull=True).first()
        if caja:
            with self.assertRaises(ValidationError):
                traz.registrar_escaneo_carga(self.U["logistica"], d, caja.codigo)

    def test_red_de_distribucion(self):
        red = traz.red_distribucion()
        self.assertTrue(any(p.recepciones for p in red["proveedores"]))
        cedi = next(d for d in red["destinos"] if d.codigo == "CEDI-CARCHI-01")
        self.assertGreaterEqual(cedi.entregados, 1)

    def test_pagina_publica_por_qr(self):
        r = self.client.get(reverse("core:trazabilidad_detalle", args=[self.agu.qr_token]))
        self.assertContains(r, self.agu.codigo)
        self.assertNotContains(r, "costo_unitario")
        r = self.client.get(reverse("core:trazabilidad") + "?codigo=" + self.agu.empaques.first().itf14)
        self.assertEqual(r.status_code, 200)

    def test_etiquetas_pdf(self):
        self.client.force_login(self.U["op.envasado"])
        for tipo in ("unidades", "cajas"):
            r = self.client.get(reverse("core:lote_etiquetas", args=[self.agu.codigo, tipo]))
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r["Content-Type"], "application/pdf")
            self.assertTrue(r.content.startswith(b"%PDF"))
