"""Asistentes por módulo: NLU, registrar con confirmación, filtrar, buscar lotes y registros, permisos, voz e historial."""
from decimal import Decimal as D

from django.core.exceptions import PermissionDenied
from django.urls import reverse

from core.chat import historial, procesar_mensaje, reiniciar
from core.chat.bots import BOTS
from core.chat.nlu import analizar, extraer_codigos
from core.models import ConversacionChat, ConteoCiclico, Equipo, LecturaIoT, Lote, MensajeChat, Pedido, \
    RegistroAuditoria

from .base import ConDemo, ConMaestros


class NLU(ConMaestros):
    def test_intenciones(self):
        casos = {"registra pH 3,9 en TQ-01": "registrar", "muestra las órdenes pendientes": "filtrar",
                 "busca el lote PT-ALM-2611-0005": "buscar_lote", "sí": "confirmar", "no, cancela": "cancelar",
                 "ayuda": "ayuda", "indicadores del mes": "kpi"}
        for texto, intencion in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(analizar(texto).intencion, intencion)

    def test_numeros_dictados_por_voz(self):
        a = analizar("registra pe hache tres punto nueve y temperatura veinticuatro en te cu cero uno")
        self.assertIn(D("3.9"), [D(str(x)) for x in a.numeros])

    def test_codigos_y_rangos(self):
        self.assertIn("17860000000086", extraer_codigos("escanea 17860000000086 en DSP-2611-0005"))
        a = analizar("pedidos del mes pasado")
        self.assertIsNotNone(a.desde)
        self.assertLess(a.desde, a.hasta)

    def test_hay_un_bot_por_modulo_y_uno_de_cliente(self):
        self.assertEqual(set(BOTS), {"ABAST", "PROD", "INV", "DIST", "VENTAS", "RRHH", "CONTA", "CLIENTE"})
        for bot in BOTS.values():
            self.assertGreaterEqual(len(bot.ejemplos), 4)


class AsistentesDemo(ConDemo):
    def hablar(self, modulo, texto, usuario, canal="TEXTO"):
        return procesar_mensaje(modulo, texto, self.U[usuario] if usuario else None, "sesion-test", canal=canal)

    def test_registrar_lectura_requiere_confirmacion(self):
        n = LecturaIoT.objects.filter(origen="MANUAL").count()
        r = self.hablar("PROD", "Registra pH 3,9 y temperatura 24 en TQ-01", "op.fermentacion")
        self.assertTrue(r["pendiente"], r["texto"])
        self.assertEqual(LecturaIoT.objects.filter(origen="MANUAL").count(), n)  # nada guardado aún
        r = self.hablar("PROD", "sí", "op.fermentacion")
        self.assertEqual(r["intencion"], "ejecutado", r["texto"])
        self.assertEqual(LecturaIoT.objects.filter(origen="MANUAL").count(), n + 2)
        self.assertTrue(RegistroAuditoria.objects.filter(accion="ASISTENTE", username="op.fermentacion").exists())

    def test_cancelar_no_registra(self):
        n = LecturaIoT.objects.count()
        self.hablar("PROD", "Registra pH 3,9 en TQ-01", "op.fermentacion")
        r = self.hablar("PROD", "no", "op.fermentacion")
        self.assertEqual(r["intencion"], "cancelar")
        self.assertEqual(LecturaIoT.objects.count(), n)
        self.assertEqual(self.hablar("PROD", "sí", "op.fermentacion")["intencion"], "confirmar")  # ya no hay nada

    def test_valor_invalido_no_se_propone(self):
        r = self.hablar("PROD", "Registra pH 25 en TQ-01", "op.fermentacion")
        self.assertFalse(r["pendiente"])
        self.assertIn("físicamente posible", r["texto"])

    def test_estacion_ajena_se_rechaza_antes_de_proponer(self):
        r = self.hablar("PROD", "Registra pH 3,9 en TQ-01", "op.almacen")
        self.assertFalse(r["pendiente"])
        self.assertIn("estación", r["texto"].lower())

    def test_conteo_por_asistente(self):
        lote = Lote.objects.filter(producto__codigo="PT-ALM-PAP-01", existencias__cantidad__gt=0).distinct().first()
        r = self.hablar("INV", f"Registra conteo del lote {lote.codigo}: 48 kg", "op.almacen")
        self.assertTrue(r["pendiente"], r["texto"])
        self.hablar("INV", "confirmo", "op.almacen")
        self.assertTrue(ConteoCiclico.objects.filter(lote=lote, cantidad_fisica=48).exists())

    def test_filtrar_buscar_lote_y_registros(self):
        r = self.hablar("ABAST", "Muestra las órdenes de compra recibidas", "compras")
        self.assertTrue(r["tabla"], r["texto"])
        lote = Lote.objects.filter(producto__codigo="PT-ALM-PAP-01").first()
        r = self.hablar("PROD", f"Busca el lote {lote.codigo}", "director")
        self.assertIn(lote.codigo, r["texto"])
        r = self.hablar("VENTAS", "Pedidos pendientes de Panadería El Trigal", "comercial")
        self.assertEqual(r["intencion"], "filtrar")
        r = self.hablar("CONTA", "¿El inventario concilia con contabilidad?", "contador")
        self.assertIn("concilia", r["texto"].lower())

    def test_codigo_itf14_desde_cualquier_bot(self):
        caja = Lote.objects.filter(empaques__isnull=False).first().empaques.first()
        r = self.hablar("INV", f"Busca la caja {caja.itf14}", "op.almacen")
        self.assertIn(caja.lote.codigo, str(r["tabla"]) + r["texto"])

    def test_indicadores_sin_inventar(self):
        r = self.hablar("DIST", "Indicadores de entregas a tiempo", "logistica")
        self.assertEqual(r["intencion"], "kpi")
        self.assertTrue(r["tabla"])

    def test_bot_de_solo_lectura_no_registra(self):
        r = self.hablar("RRHH", "Registra un usuario nuevo", "director")
        self.assertFalse(r["pendiente"])

    def test_sin_acceso_al_modulo(self):
        with self.assertRaises(PermissionDenied):
            self.hablar("CONTA", "saldo de caja", "op.almacen")
        with self.assertRaises(PermissionDenied):
            self.hablar("PROD", "hola", None)

    def test_voz_y_texto_comparten_historial(self):
        reiniciar("VENTAS", self.U["comercial"])
        self.hablar("VENTAS", "clientes mayoristas", "comercial", canal="VOZ")
        self.hablar("VENTAS", "pedidos de la tienda en línea", "comercial")
        h = historial("VENTAS", self.U["comercial"])
        self.assertEqual([m["autor"] for m in h], ["USUARIO", "ASIST", "USUARIO", "ASIST"])
        self.assertEqual(h[0]["canal"], "VOZ")
        self.assertEqual(h[2]["canal"], "TEXTO")
        self.assertTrue(all(m.get("texto") for m in h))

    def test_respuesta_trae_frase_para_voz(self):
        r = self.hablar("INV", "¿Qué productos están bajo el mínimo?", "op.almacen", canal="VOZ")
        self.assertTrue(r["voz"])
        self.assertLessEqual(len(r["voz"]), 240)


class AsistenteCliente(ConDemo):
    def hablar(self, texto, sesion="anon-1"):
        return procesar_mensaje("CLIENTE", texto, None, sesion)

    def test_catalogo_y_trazabilidad_publica(self):
        r = self.hablar("¿Qué almidones tienen?")
        self.assertIn("Almidón Nativo de Papa", str(r["tabla"]))
        self.assertNotIn("Aguardiente", str(r["tabla"]))
        unidad = Lote.objects.filter(unidades__isnull=False).first().unidades.first()
        r = self.hablar(f"Rastrea mi botella {unidad.serial}")
        self.assertIn(unidad.lote.codigo, r["texto"])
        self.assertNotIn("costo", r["texto"].lower())

    def test_estado_de_pedido_exige_correo(self):
        p = Pedido.objects.exclude(email="").first()
        sin = self.hablar(f"Estado de mi pedido {p.codigo}")
        self.assertNotIn(p.get_estado_display(), sin["texto"])
        malo = self.hablar(f"Estado de mi pedido {p.codigo} con mi correo otro@ejemplo.ec")
        self.assertNotIn(p.get_estado_display(), malo["texto"])
        bien = self.hablar(f"Estado de mi pedido {p.codigo} con mi correo {p.email}")
        self.assertIn(p.get_estado_display().lower(), bien["texto"].lower())

    def test_historial_anonimo_por_sesion(self):
        self.hablar("hola", sesion="s1")
        self.hablar("hola", sesion="s2")
        self.assertEqual(ConversacionChat.objects.filter(modulo="CLIENTE", usuario__isnull=True).count(), 2)


class AsistenteHTTP(ConDemo):
    def test_endpoint_web_y_api(self):
        self.client.force_login(self.U["op.fermentacion"])
        r = self.client.post(reverse("core:asistente_api", args=["PROD"]),
                             {"texto": "registra ph 3,9 en TQ-01", "canal": "VOZ"}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["pendiente"])
        r = self.client.post("/api/asistente/prod/", {"texto": "sí", "canal": "VOZ"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["intencion"], "ejecutado")
        h = self.client.get(reverse("core:asistente_historial", args=["PROD"])).json()
        self.assertTrue(any(m["canal"] == "VOZ" for m in h["mensajes"]))
        self.assertEqual(MensajeChat.objects.filter(conversacion__usuario=self.U["op.fermentacion"]).count(), 4)

    def test_cliente_anonimo_por_http(self):
        r = self.client.post(reverse("core:asistente_api", args=["CLIENTE"]), {"texto": "¿qué licores tienen?"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse("core:asistente_api", args=["PROD"]), {"texto": "hola"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)
