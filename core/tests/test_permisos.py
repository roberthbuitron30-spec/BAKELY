"""Módulo 6 · RBAC por módulo y nivel, regla de estación, auditoría de denegaciones."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import Modulo, Nivel, PermisoModulo, RegistroAuditoria, Zona
from core.permissions import mapa_modulos, nivel, puede, puede_editar_estacion
from core.services import inventario as inv

from .base import ConMaestros


class MatrizRoles(ConMaestros):
    def test_admin_autoriza_todo(self):
        self.assertTrue(all(v == Nivel.AUTORIZAR for v in mapa_modulos(self.U["director"]).values()))

    def test_niveles_por_rol(self):
        casos = [("compras", Modulo.ABASTECIMIENTO, Nivel.AUTORIZAR), ("compras", Modulo.VENTAS, Nivel.VER),
                 ("comercial", Modulo.VENTAS, Nivel.AUTORIZAR), ("comercial", Modulo.ABASTECIMIENTO, Nivel.NINGUNO),
                 ("logistica", Modulo.DISTRIBUCION, Nivel.AUTORIZAR), ("contador", Modulo.CONTABILIDAD, Nivel.AUTORIZAR),
                 ("contador", Modulo.INVENTARIOS, Nivel.VER), ("op.almacen", Modulo.CONTABILIDAD, Nivel.NINGUNO),
                 ("op.destilacion", Modulo.PRODUCCION, Nivel.MODIFICAR), ("cliente.demo", Modulo.PRODUCCION, Nivel.NINGUNO)]
        for usuario, modulo, esperado in casos:
            with self.subTest(usuario=usuario, modulo=modulo):
                self.assertEqual(nivel(self.U[usuario], modulo), esperado)

    def test_permiso_propio_reemplaza_al_rol(self):
        u = self.U["comercial"]
        PermisoModulo.objects.create(perfil=u.perfil, modulo=Modulo.ABASTECIMIENTO, nivel=Nivel.CREAR)
        u = type(u).objects.get(pk=u.pk)
        self.assertEqual(nivel(u, Modulo.ABASTECIMIENTO), Nivel.CREAR)
        PermisoModulo.objects.filter(perfil=u.perfil).update(nivel=Nivel.NINGUNO)
        u = type(u).objects.get(pk=u.pk)
        self.assertFalse(puede(u, Modulo.ABASTECIMIENTO))

    def test_usuario_desactivado_baja_a_lectura(self):
        u = self.U["logistica"]
        u.perfil.estacion_activa = False
        u.perfil.save()
        self.assertEqual(nivel(u, Modulo.DISTRIBUCION), Nivel.VER)
        self.assertFalse(puede_editar_estacion(u, "ALMACEN"))


class ReglaEstacion(ConMaestros):
    def test_operario_solo_su_estacion(self):
        op = self.U["op.destilacion"]
        self.assertTrue(puede_editar_estacion(op, "DESTILACION"))
        self.assertFalse(puede_editar_estacion(op, "FERMENTACION"))

    def test_roles_con_estacion_asignada(self):
        self.assertTrue(puede_editar_estacion(self.U["compras"], "RECEPCION"))
        self.assertTrue(puede_editar_estacion(self.U["logistica"], "ALMACEN"))
        self.assertFalse(puede_editar_estacion(self.U["comercial"], "ALMACEN"))

    def test_movimiento_de_otra_estacion_se_bloquea_y_audita(self):
        d = self.demo()
        lote = d.comprar("PRV-EXT-03", "EMP-BOT-003", 50, self.D("0.6"), 0, 2)
        antes = RegistroAuditoria.objects.filter(accion="DENEGADO").count()
        with self.assertRaises(PermissionDenied):
            inv.registrar_movimiento(user=self.U["op.destilacion"], tipo="MERMA", lote=lote, cantidad=1,
                                     ubicacion_origen=lote.existencias.first().ubicacion, motivo_merma="ROTURA",
                                     ubicacion_destino=self.ub(Zona.MER))
        self.assertEqual(RegistroAuditoria.objects.filter(accion="DENEGADO").count(), antes + 1)


class VistasProtegidas(ConMaestros):
    def test_cada_rol_ve_sus_modulos(self):
        casos = [("contador", "core:contabilidad", 200), ("contador", "core:abastecimiento", 200),
                 ("comercial", "core:abastecimiento", 403), ("op.almacen", "core:contabilidad", 403),
                 ("op.almacen", "core:usuarios", 403), ("director", "core:usuarios", 200),
                 ("cliente.demo", "core:planta_dashboard", 403)]
        for usuario, ruta, codigo in casos:
            with self.subTest(usuario=usuario, ruta=ruta):
                self.client.force_login(self.U[usuario])
                self.assertEqual(self.client.get(reverse(ruta)).status_code, codigo)

    def test_anonimo_va_al_login(self):
        r = self.client.get(reverse("core:inventarios"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("core:login"), r["Location"])

    def test_post_sin_nivel_de_escritura_se_niega_y_audita(self):
        self.client.force_login(self.U["contador"])  # VER en abastecimiento
        r = self.client.post(reverse("core:abastecimiento"), {})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(RegistroAuditoria.objects.filter(accion="DENEGADO", username="contador").exists())

    def test_edicion_de_usuario_queda_en_bitacora(self):
        self.client.force_login(self.U["director"])
        u = self.U["comercial"]
        datos = {"username": u.username, "first_name": "Diego", "last_name": "Comercial", "email": u.email,
                 "rol": "COMERCIAL", "estacion": "", "cargo": "Jefe comercial", "estacion_activa": "on",
                 "is_active": "on", "mod_ABAST": "2"}
        r = self.client.post(reverse("core:usuario_editar", args=[u.pk]), datos)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        self.assertEqual(nivel(type(u).objects.get(pk=u.pk), Modulo.ABASTECIMIENTO), Nivel.CREAR)
        ev = RegistroAuditoria.objects.filter(accion="EDITAR", modulo=Modulo.TALENTO).latest("id")
        self.assertIn("permisos", ev.cambios)


class Bitacora(ConMaestros):
    def test_bitacora_es_inmutable(self):
        ev = RegistroAuditoria.objects.create(accion="CREAR", username="x")
        ev.detalle = "cambio"
        with self.assertRaises(ValidationError):
            ev.save()
        with self.assertRaises(ValidationError):
            ev.delete()

    def test_login_y_login_fallido_se_registran(self):
        self.client.post(reverse("core:login"), {"username": "compras", "password": "mala"})
        self.assertTrue(RegistroAuditoria.objects.filter(accion="LOGIN_KO").exists())
        self.client.post(reverse("core:login"), {"username": "compras", "password": "Bakely2026!"})
        self.assertTrue(RegistroAuditoria.objects.filter(accion="LOGIN", username="compras").exists())
