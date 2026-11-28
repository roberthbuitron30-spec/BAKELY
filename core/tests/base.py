"""Fixtures compartidos: maestros del seed (rápido) y la operación demo completa (integración)."""
import io
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from core.management.commands.seed_bakely import Demo
from core.models import Producto, UbicacionWMS

User = get_user_model()


class ConMaestros(TestCase):
    """Productos, ubicaciones, equipos, usuarios por rol, proveedores, clientes y plan de cuentas."""
    D = D

    @classmethod
    def setUpTestData(cls):
        call_command("seed_bakely", stdout=io.StringIO())
        cls.U = {u.username: u for u in User.objects.select_related("perfil")}
        cls.P = {p.codigo: p for p in Producto.objects.all()}

    def demo(self):
        """Ayudante con los mismos flujos del seed (compras, producción, venta) para armar escenarios."""
        return Demo(io.StringIO())

    @staticmethod
    def ub(zona):
        return UbicacionWMS.objects.filter(zona=zona).order_by("id").first()


class ConDemo(TestCase):
    """Cuatro meses de operación generados por los servicios (como el comando seed_bakely --demo)."""
    D = D

    @classmethod
    def setUpTestData(cls):
        call_command("seed_bakely", "--demo", stdout=io.StringIO())
        cls.U = {u.username: u for u in User.objects.select_related("perfil")}
        cls.P = {p.codigo: p for p in Producto.objects.all()}

