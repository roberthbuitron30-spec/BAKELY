"""Módulo 7 y analítica: partida doble, conciliación y KPIs que dicen «sin dato» cuando no hay base."""
from decimal import Decimal as D

from django.core.exceptions import ValidationError
from django.db.models import Sum

from core.models import AsientoContable, LineaAsiento, MovimientoKardex, Producto
from core.services import analitica, contabilidad as conta

from .base import ConDemo, ConMaestros


class PartidaDoble(ConMaestros):
    def test_asiento_descuadrado_se_rechaza(self):
        with self.assertRaises(ValidationError):
            conta.crear_asiento(user=self.U["contador"], descripcion="x", origen="AJUSTE",
                                lineas=[(conta.CTA["INV_MP"], D("10"), D("0"), ""), (conta.CTA["CXP_EXT"], D("0"), D("9"), "")])

    def test_cuenta_de_grupo_no_acepta_movimientos(self):
        from core.models import CuentaContable
        grupo = CuentaContable.objects.filter(acepta_movimiento=False).first()
        with self.assertRaises(ValidationError):
            conta.crear_asiento(user=self.U["contador"], descripcion="x", origen="AJUSTE",
                                lineas=[(grupo.codigo, D("1"), D("0"), ""), (conta.CTA["CXP_EXT"], D("0"), D("1"), "")])

    def test_compra_genera_asiento_inventario_contra_proveedores(self):
        lote = self.demo().comprar("PRV-EXT-03", "EMP-BOT-003", 100, D("0.60"), 0, 2)
        mov = MovimientoKardex.objects.get(lote=lote, tipo="ENTRADA")
        a = mov.asientos.get()
        lineas = {l.cuenta.codigo: (l.debe, l.haber) for l in a.lineas.all()}
        self.assertEqual(lineas[conta.CTA["INV_INS"]], (D("60.00"), D("0")))
        self.assertEqual(lineas[conta.CTA["CXP_EXT"]], (D("0"), D("60.00")))


class ContabilidadDemo(ConDemo):
    def test_todos_los_asientos_cuadran(self):
        for a in AsientoContable.objects.prefetch_related("lineas"):
            s = a.lineas.aggregate(d=Sum("debe"), h=Sum("haber"))
            self.assertEqual(s["d"], s["h"], a.numero)

    def test_balance_cuadra_y_concilia_con_inventario(self):
        bc = conta.balance_comprobacion()
        self.assertTrue(bc["cuadra"])
        self.assertGreater(bc["total_debe"], 0)
        c = conta.conciliacion_inventario()
        self.assertTrue(c["concilia"], c["filas"])
        self.assertEqual(c["sin_costo"], [])

    def test_estado_de_resultados_coherente(self):
        er = conta.estado_resultados()
        self.assertGreater(er["ventas_netas"], 0)
        self.assertGreater(er["costos"], 0)
        self.assertEqual(er["margen_bruto"], er["ventas_netas"] - er["costos"])
        from core.models import Venta
        facturado = sum(v.subtotal for v in Venta.objects.all())
        dev = LineaAsiento.objects.filter(cuenta__codigo=conta.CTA["DEVOL"]).aggregate(d=Sum("debe"), h=Sum("haber"))
        self.assertEqual(er["ventas_netas"], facturado - ((dev["d"] or 0) - (dev["h"] or 0)))

    def test_libro_mayor_saldo_igual_a_saldo_cuenta(self):
        cod = conta.CTA["INV_PT"]
        self.assertEqual(conta.libro_mayor(cod)["saldo"], conta.saldo_cuenta(cod))


class AnaliticaSinDatos(ConMaestros):
    """Con maestros pero sin operación: ningún indicador debe inventar una cifra."""

    def test_indicadores_sin_base_dicen_por_que(self):
        for modulo, panel in analitica.PANELES.items():
            for i in panel()["indicadores"]:
                with self.subTest(modulo=modulo, indicador=i["clave"]):
                    if i["valor"] is None:
                        self.assertFalse(i["disponible"])
                        self.assertTrue(i["motivo"])
        prod = {i["clave"]: i for i in analitica.produccion()["indicadores"]}
        self.assertFalse(prod["cumplimiento_plan"]["disponible"])
        self.assertFalse(prod["rendimiento_almidon"]["disponible"])
        vtas = {i["clave"]: i for i in analitica.ventas()["indicadores"]}
        self.assertFalse(vtas["ventas"]["disponible"])
        self.assertFalse(vtas["tasa_reclamos"]["disponible"])

    def test_punto_de_reorden_exige_historia(self):
        r = analitica.punto_reorden(self.P["PT-ALM-PAP-01"])
        self.assertFalse(r["disponible"])
        self.assertTrue(r["motivo"])

    def test_sin_sensores_verificados_se_informa(self):
        self.assertIn("Ningún equipo", analitica.produccion()["nota_sensores"])


class AnaliticaDemo(ConDemo):
    def test_kpis_calculados_con_datos_reales(self):
        prod = {i["clave"]: i for i in analitica.produccion()["indicadores"]}
        self.assertTrue(prod["cumplimiento_plan"]["disponible"])
        self.assertTrue(D("10") < prod["rendimiento_almidon"]["valor"] < D("30"))
        self.assertTrue(prod["recuperacion_alcohol"]["disponible"])
        ab = analitica.abastecimiento()
        self.assertTrue(any(x["recepciones"] for x in ab["por_proveedor"]))
        dist = {i["clave"]: i for i in analitica.distribucion()["indicadores"]}
        self.assertTrue(dist["entregas_a_tiempo"]["disponible"])
        self.assertLess(dist["entregas_a_tiempo"]["valor"], 100)  # la demo incluye entregas tardías

    def test_punto_de_reorden_con_historia(self):
        r = analitica.punto_reorden(Producto.objects.get(codigo="MP-TUB-001"))
        self.assertTrue(r["disponible"], r.get("motivo"))
        self.assertAlmostEqual(float(r["valor"]), float(r["demanda_diaria"] * r["lead_time"] + r["stock_seguridad"]), delta=0.01)

    def test_resumen_por_modulo(self):
        for m in analitica.PANELES:
            self.assertTrue(analitica.resumen_kpis(m))
