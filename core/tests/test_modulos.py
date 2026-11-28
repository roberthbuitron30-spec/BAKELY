"""Flujos de los módulos 1-5 ejecutados por los servicios (la misma vía que usan pantallas, API y asistentes)."""
from datetime import timedelta
from decimal import Decimal as D

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from core.models import (
    ConteoCiclico, Destino, Equipo, Existencia, Lote, MovimientoKardex, OrdenCompra, Pedido, Reclamo, Reserva, Zona,
    Cliente, Proveedor, Vehiculo,
)
from core.services import abastecimiento as abast, distribucion as dist, inventario as inv, produccion as prod, \
    ventas as vtas

from .base import ConMaestros


# --------------------------------------------------------------------------- 1 · Abastecimiento
class Abastecimiento(ConMaestros):
    def _oc(self, sku="MP-TUB-001", cantidad=1000, prov="PRV-INT-01"):
        return abast.crear_orden_compra(self.U["compras"], proveedor=Proveedor.objects.get(codigo=prov),
                                        lineas=[(self.P[sku], cantidad, D("0.30"))],
                                        fecha_entrega_prometida=timezone.localdate() + timedelta(days=3))

    def test_oc_nace_en_borrador_y_no_se_recibe_sin_aprobar(self):
        oc = self._oc()
        self.assertEqual(oc.estado, OrdenCompra.Estado.BORRADOR)
        self.assertEqual(oc.total, D("300.00"))
        with self.assertRaises(ValidationError):
            abast.recibir_linea(self.U["compras"], oc.detalles.first(), cantidad_recibida=10, ubicacion=self.ub(Zona.REC),
                                inspeccion={"humedad_pct": 78, "impurezas_pct": 1, "materia_seca_pct": 22})

    def test_comercial_no_puede_crear_oc(self):
        with self.assertRaises(PermissionDenied):
            abast.crear_orden_compra(self.U["comercial"], proveedor=Proveedor.objects.first(),
                                     lineas=[(self.P["MP-TUB-001"], 10, D("1"))],
                                     fecha_entrega_prometida=timezone.localdate())

    def test_recepcion_conforme_libera_lote_y_genera_entrada_costeada(self):
        oc = self._oc()
        abast.aprobar_orden_compra(self.U["compras"], oc)
        rec = abast.recibir_linea(self.U["compras"], oc.detalles.first(), cantidad_recibida=1000, cantidad_rechazada=20,
                                  ubicacion=self.ub(Zona.REC),
                                  inspeccion={"humedad_pct": 78, "impurezas_pct": 1.5, "materia_seca_pct": 22})
        self.assertTrue(rec.conforme)
        self.assertEqual(rec.lote.estado, Lote.Estado.LIBERADO)
        self.assertEqual(rec.lote.stock_actual, D("980"))
        mov = MovimientoKardex.objects.get(recepcion=rec)
        self.assertEqual((mov.tipo, mov.costo_unitario), ("ENTRADA", D("0.30")))
        oc.refresh_from_db()
        # Lo rechazado sigue pendiente: el proveedor debe reponerlo.
        self.assertEqual(oc.estado, OrdenCompra.Estado.PARCIAL)
        self.assertEqual(oc.detalles.first().pendiente, D("20"))

    def test_pc1_con_desviacion_o_dato_faltante_deja_cuarentena(self):
        oc = self._oc()
        abast.aprobar_orden_compra(self.U["compras"], oc)
        rec = abast.recibir_linea(self.U["compras"], oc.detalles.first(), cantidad_recibida=500, ubicacion=self.ub(Zona.REC),
                                  inspeccion={"humedad_pct": 85, "impurezas_pct": 1, "materia_seca_pct": 20})
        self.assertFalse(rec.conforme)
        self.assertEqual(rec.lote.estado, Lote.Estado.CUARENTENA)
        rec2 = abast.recibir_linea(self.U["compras"], oc.detalles.first(), cantidad_recibida=100, ubicacion=self.ub(Zona.REC),
                                   inspeccion={"humedad_pct": 78})
        self.assertEqual(rec2.lote.estado, Lote.Estado.CUARENTENA)

    def test_necesidades_de_compra_por_receta_y_minimos(self):
        prod.crear_orden(self.U["director"], producto=self.P["PT-ALM-PAP-01"], cantidad_planificada=100)
        nec = {n["producto"].codigo: n for n in abast.necesidades_de_compra()}
        self.assertIn("MP-TUB-001", nec)
        self.assertEqual(nec["MP-TUB-001"]["requerido_produccion"], D("600"))  # 6 kg de papa por kg de almidón


# --------------------------------------------------------------------------- 2 · Producción
class Produccion(ConMaestros):
    def test_almidon_completo_rendimiento_y_liberacion(self):
        d = self.demo()
        papa = d.comprar("PRV-INT-01", "MP-TUB-001", 1600, D("0.32"), 0, 3,
                         inspeccion={"humedad_pct": 78, "impurezas_pct": 1.8, "materia_seca_pct": 21})
        d.comprar("PRV-EXT-04", "EMP-SAC-004", 50, D("0.85"), 0, 2)
        pt = d.almidon("PT-ALM-PAP-01", "MP-TUB-001", papa, 5, D("1500"), D("250"), D("11.4"))
        self.assertEqual(pt.estado, Lote.Estado.LIBERADO)
        self.assertEqual(pt.orden.__class__.objects.get(pk=pt.orden_id).estado, "CERRADA")  # etapa tardía no la reabre
        self.assertIn(papa, pt.lotes_origen.all())
        b = pt.orden.balance_materia()
        self.assertAlmostEqual(float(b["rendimiento_pct"]), 250 / 1500 * 100, places=1)
        # Costo del PT = costo de papa + sacos consumidos, prorrateado
        self.assertAlmostEqual(float(pt.costo_unitario), (1500 * 0.32 + 10 * 0.85) / 250, places=3)

    def test_almidon_humedo_no_se_libera_sin_forzar(self):
        d = self.demo()
        papa = d.comprar("PRV-INT-01", "MP-TUB-001", 700, D("0.32"), 0, 3,
                         inspeccion={"humedad_pct": 78, "impurezas_pct": 1.8, "materia_seca_pct": 21})
        d.comprar("PRV-EXT-04", "EMP-SAC-004", 50, D("0.85"), 0, 2)
        op = prod.crear_orden(self.U["director"], producto=self.P["PT-ALM-PAP-01"], cantidad_planificada=100)
        prod.consumir_insumo(self.U["op.recepcion"], op, lote=papa, cantidad=600)
        lote, _ = prod.registrar_produccion(self.U["op.almidones"], op, cantidad=100, ubicacion=self.ub(Zona.ALM_SECOS))
        prod.registrar_etapa(self.U["op.almidones"], op, estacion="ALMIDONES", etapa="Secado", control="PC-2", lote=lote,
                             variables={"temp_secado_c": 47, "humedad_final_pct": 14.2})
        lote.refresh_from_db()
        self.assertFalse(lote.puede_liberarse()[0])
        with self.assertRaises(ValidationError):
            prod.liberar_lote(self.U["director"], lote)
        prod.liberar_lote(self.U["director"], lote, forzar=True, motivo="Resecado aprobado")
        lote.refresh_from_db()
        self.assertEqual(lote.estado, Lote.Estado.LIBERADO)

    def test_consumo_exige_lote_liberado(self):
        d = self.demo()
        papa = d.comprar("PRV-INT-01", "MP-TUB-001", 100, D("0.32"), 0, 3, inspeccion={"humedad_pct": 90})
        self.assertEqual(papa.estado, Lote.Estado.CUARENTENA)
        op = prod.crear_orden(self.U["director"], producto=self.P["PT-ALM-PAP-01"], cantidad_planificada=10)
        with self.assertRaises(ValidationError):
            prod.consumir_insumo(self.U["op.recepcion"], op, lote=papa, cantidad=50)

    def test_pcc1_metanol_alto_bloquea_aguardiente(self):
        d = self.demo()
        d.comprar("PRV-EXT-02", "MP-LEV-002", D("1"), D("38"), 0, 2)
        d.comprar("PRV-EXT-03", "EMP-BOT-003", 100, D("0.6"), 0, 2)
        op = prod.crear_orden(self.U["director"], producto=self.P["PT-LIC-AGU-01"], cantidad_planificada=24)
        alb = Equipo.objects.get(codigo="ALB-01")
        reg = prod.registrar_etapa(self.U["op.destilacion"], op, estacion="DESTILACION", etapa="Destilación",
                                   control="PCC-1", equipo=alb, corte=dict(
                                       alambique=alb, volumen_carga_l=200, abv_carga=D("9.5"), cabezas_l=D("1.6"),
                                       abv_cabezas=D("78"), corazon_l=D("21"), abv_corazon=D("68"), colas_l=D("9"),
                                       abv_colas=D("25"), temp_vapor_corte_cabeza_c=D("80"),
                                       temp_vapor_corte_cola_c=D("94"), metanol_mg_100ml_aa=D("900")))
        self.assertFalse(reg.conforme)

    def test_operario_no_registra_etapa_de_otra_estacion(self):
        op = prod.crear_orden(self.U["director"], producto=self.P["PT-LIC-AGU-01"], cantidad_planificada=24)
        with self.assertRaises(PermissionDenied):
            prod.registrar_etapa(self.U["op.almidones"], op, estacion="FERMENTACION", etapa="Inoculación",
                                 control="PC-3", variables={"ph": 4.0, "temp_c": 24, "brix_inicial": 18})

    def test_lectura_manual_marca_origen_y_alerta(self):
        tq = Equipo.objects.get(codigo="TQ-01")
        l = prod.registrar_lectura_manual(self.U["op.fermentacion"], equipo=tq, variable="PH", valor=D("4.6"))
        self.assertEqual(l.origen, "MANUAL")
        self.assertTrue(l.fuera_de_rango)
        tq.refresh_from_db()
        with self.assertRaises(PermissionDenied):
            prod.registrar_lectura_manual(self.U["op.almacen"], equipo=tq, variable="PH", valor=D("4"))


# --------------------------------------------------------------------------- 3 · Inventarios
class Inventarios(ConMaestros):
    def setUp(self):
        self.lote = self.demo().comprar("PRV-EXT-03", "EMP-BOT-003", 100, D("0.60"), 0, 2)
        self.ubic = self.lote.existencias.first().ubicacion

    def test_movimiento_exige_documento_de_origen(self):
        u = self.U["director"]
        with self.assertRaises(ValidationError):
            inv.registrar_movimiento(user=u, tipo="ENTRADA", lote=self.lote, cantidad=5, ubicacion_destino=self.ubic)
        with self.assertRaises(ValidationError):
            inv.registrar_movimiento(user=u, tipo="MERMA", lote=self.lote, cantidad=1, ubicacion_origen=self.ubic,
                                     ubicacion_destino=self.ub(Zona.MER))
        with self.assertRaises(ValidationError):
            inv.registrar_movimiento(user=u, tipo="AJUSTE", lote=self.lote, cantidad=1, ubicacion_destino=self.ubic)

    def test_no_permite_stock_negativo(self):
        with self.assertRaises(ValidationError):
            inv.registrar_movimiento(user=self.U["op.almacen"], tipo="TRANSF", lote=self.lote, cantidad=101,
                                     ubicacion_origen=self.ubic, ubicacion_destino=self.ub(Zona.DESP))

    def test_merma_con_motivo_descarga_y_contabiliza(self):
        mov = inv.registrar_movimiento(user=self.U["op.almacen"], tipo="MERMA", lote=self.lote, cantidad=3,
                                       ubicacion_origen=self.ubic, ubicacion_destino=self.ub(Zona.MER),
                                       motivo_merma="ROTURA")
        self.assertEqual(mov.saldo_lote, D("100"))  # sigue en planta, ahora en ZONA-MER
        self.assertEqual(Existencia.objects.get(lote=self.lote, ubicacion=self.ubic).cantidad, D("97"))
        self.assertTrue(mov.asientos.exists())

    def test_conteo_no_cambia_stock_hasta_ajuste_autorizado(self):
        c = inv.registrar_conteo(self.U["op.almacen"], lote=self.lote, ubicacion=self.ubic, cantidad_fisica=96)
        self.assertEqual(c.diferencia, D("-4"))
        self.assertEqual(self.lote.stock_actual, D("100"))
        with self.assertRaises(PermissionDenied):
            inv.ajustar_por_conteo(self.U["op.almacen"], c)
        inv.ajustar_por_conteo(self.U["director"], c)
        self.assertEqual(Lote.objects.get(pk=self.lote.pk).stock_actual, D("96"))
        self.assertTrue(ConteoCiclico.objects.get(pk=c.pk).ajustado)

    def test_picking_fefo(self):
        d = self.demo()
        d.comprar("PRV-EXT-04", "EMP-SAC-004", 50, D("0.85"), 0, 2)
        papa = d.comprar("PRV-INT-01", "MP-TUB-001", 3200, D("0.32"), 0, 3,
                         inspeccion={"humedad_pct": 78, "impurezas_pct": 1.8, "materia_seca_pct": 21})
        viejo = d.almidon("PT-ALM-PAP-01", "MP-TUB-001", papa, 5, D("1500"), D("250"), D("11"))
        nuevo = d.almidon("PT-ALM-PAP-01", "MP-TUB-001", papa, 9, D("1500"), D("250"), D("11"))
        Lote.objects.filter(pk=nuevo.pk).update(fecha_caducidad=viejo.fecha_caducidad - timedelta(days=30))
        plan, faltante = inv.sugerir_picking(self.P["PT-ALM-PAP-01"], D("300"))
        self.assertEqual(faltante, 0)
        self.assertEqual(plan[0]["lote"].pk, nuevo.pk)  # caduca antes → sale primero


# --------------------------------------------------------------------------- 4-5 · Ventas y distribución
class VentasDistribucion(ConMaestros):
    def setUp(self):
        d = self.demo()
        d.comprar("PRV-EXT-04", "EMP-SAC-004", 50, D("0.85"), 0, 2)
        papa = d.comprar("PRV-INT-01", "MP-TUB-001", 1600, D("0.32"), 0, 3,
                         inspeccion={"humedad_pct": 78, "impurezas_pct": 1.8, "materia_seca_pct": 21})
        self.pt = d.almidon("PT-ALM-PAP-01", "MP-TUB-001", papa, 5, D("1500"), D("250"), D("11"))
        self.cli = Cliente.objects.get(codigo="CLI-0001")

    def _pedido(self, cantidad=50):
        return vtas.crear_pedido(self.U["comercial"], cliente=self.cli, destino=self.cli.destinos.first(),
                                 lineas=[(self.P["PT-ALM-PAP-01"], cantidad)])

    def test_reserva_bloquea_stock_para_otro_pedido(self):
        p1 = self._pedido(200)
        vtas.reservar_pedido(self.U["comercial"], p1)
        self.assertEqual(Reserva.objects.filter(detalle_pedido__pedido=p1, activa=True).count(), 1)
        p2 = self._pedido(100)
        with self.assertRaises(ValidationError):
            vtas.reservar_pedido(self.U["comercial"], p2)
        self.assertFalse(Reserva.objects.filter(detalle_pedido__pedido=p2).exists())  # todo o nada

    def test_ciclo_pedido_despacho_entrega_factura(self):
        p = self._pedido(50)
        vtas.reservar_pedido(self.U["comercial"], p)
        d = dist.crear_despacho(self.U["logistica"], destino=p.destino, pedidos=[p],
                                fecha_programada=timezone.now(), vehiculo=Vehiculo.objects.first())
        self.assertEqual(d.detalles.get().lote, self.pt)
        d.detalles.update(pickeado=True)
        dist.confirmar_despacho(self.U["logistica"], d)
        self.assertEqual(Lote.objects.get(pk=self.pt.pk).stock_actual, D("200"))
        self.assertTrue(MovimientoKardex.objects.filter(despacho=d, tipo="SALIDA").exists())
        dist.registrar_entrega(self.U["logistica"], d, resultado="COMPLETO", recibido_por="Panadería",
                               costo_logistico=D("6"), distancia_km=D("9"))
        p.refresh_from_db()
        self.assertEqual(p.estado, Pedido.Estado.ENTREGADO)
        venta = vtas.facturar_pedido(self.U["comercial"], p)
        base = D("50") * self.P["PT-ALM-PAP-01"].precio_venta
        self.assertEqual(venta.subtotal, base)
        self.assertEqual(venta.iva, (base * self.P["PT-ALM-PAP-01"].tarifa_iva_pct / 100).quantize(D("0.01")))
        self.assertEqual(venta.total, venta.subtotal + venta.iva)

    def test_confirmar_sin_picking_se_rechaza(self):
        p = self._pedido(10)
        vtas.reservar_pedido(self.U["comercial"], p)
        d = dist.crear_despacho(self.U["logistica"], destino=p.destino, pedidos=[p], fecha_programada=timezone.now())
        with self.assertRaises(ValidationError):
            dist.confirmar_despacho(self.U["logistica"], d)

    def test_tienda_exige_mayoria_de_edad_para_licor(self):
        with self.assertRaises(ValidationError):
            vtas.crear_pedido(None, cliente=self.cli, lineas=[(self.P["PT-LIC-AGU-01"], 1)], desde_tienda=True,
                              declara_mayor_edad=False)

    def test_reclamo_y_devolucion_reingresa_a_merma(self):
        p = self._pedido(20)
        vtas.reservar_pedido(self.U["comercial"], p)
        d = dist.crear_despacho(self.U["logistica"], destino=p.destino, pedidos=[p], fecha_programada=timezone.now())
        d.detalles.update(pickeado=True)
        dist.confirmar_despacho(self.U["logistica"], d)
        r = vtas.registrar_reclamo(self.U["comercial"], tipo=Reclamo.Tipo.DEVOLUCION, pedido=p, lote=self.pt,
                                   cantidad_devuelta=2, descripcion="Saco roto")
        vtas.procesar_devolucion(self.U["comercial"], r, nota_credito=False, resolucion="Reingreso")
        mov = MovimientoKardex.objects.get(reclamo=r)
        self.assertEqual((mov.tipo, mov.ubicacion_destino.zona), ("DEVOLUCION", Zona.MER))

    def test_ruta_ordena_por_prioridad(self):
        despachos = []
        for cod, prio in (("CLI-0001", 2), ("CLI-0003", 1)):
            cli = Cliente.objects.get(codigo=cod)
            p = vtas.crear_pedido(self.U["comercial"], cliente=cli, destino=cli.destinos.first(),
                                  lineas=[(self.P["PT-ALM-PAP-01"], 10)], prioridad=prio)
            vtas.reservar_pedido(self.U["comercial"], p)
            despachos.append(dist.crear_despacho(self.U["logistica"], destino=p.destino, pedidos=[p],
                                                 fecha_programada=timezone.now(), prioridad=prio))
        ruta = dist.crear_ruta(self.U["logistica"], despachos=despachos, km_inicio=D("1000"))
        orden = list(ruta.despachos.order_by("orden_en_ruta").values_list("prioridad", flat=True))
        self.assertEqual(orden, [1, 2])
        dist.cerrar_ruta(self.U["logistica"], ruta, km_fin=D("1042"))
        ruta.refresh_from_db()
        self.assertEqual(ruta.distancia_km, D("42"))
