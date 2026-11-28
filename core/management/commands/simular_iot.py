"""
Genera lecturas SIMULADAS para los equipos con límites definidos.

Uso:
    python manage.py simular_iot                 # una ronda
    python manage.py simular_iot --rondas 20 --intervalo 5
    python manage.py simular_iot --fuera 0.1     # 10 % de lecturas fuera de rango

Todas las lecturas quedan con origen=SIMULADO: la analítica y el tablero las distinguen
de las de un dispositivo real.
"""
import random
import time
from decimal import Decimal

from django.core.management.base import BaseCommand

from core.models import Equipo, LecturaIoT
from core.services.iot import RANGO_FISICO, procesar_lectura_iot


def valor_simulado(minimo, maximo, prob_fuera=0.0, rnd=random, variable=None):
    minimo, maximo = float(minimo), float(maximo)
    ancho = maximo - minimo or 1.0
    if rnd.random() < prob_fuera:
        v = maximo + ancho * rnd.uniform(0.05, 0.3) if rnd.random() < .5 else minimo - ancho * rnd.uniform(0.05, 0.3)
    else:
        v = rnd.uniform(minimo + ancho * .1, maximo - ancho * .1)
    lo, hi = RANGO_FISICO.get(variable, (v, v))
    return Decimal(str(round(min(max(v, lo), hi), 2)))


class Command(BaseCommand):
    help = "Genera lecturas simuladas (origen SIMULADO) para equipos con límites."

    def add_arguments(self, parser):
        parser.add_argument("--rondas", type=int, default=1)
        parser.add_argument("--intervalo", type=float, default=0)
        parser.add_argument("--fuera", type=float, default=0.0, help="Probabilidad de lectura fuera de rango (0-1).")
        parser.add_argument("--semilla", type=int, default=None)

    def handle(self, *args, **o):
        rnd = random.Random(o["semilla"])
        total = alertas = 0
        for ronda in range(o["rondas"]):
            for eq in Equipo.objects.exclude(limites={}):
                for var, (mn, mx) in eq.limites.items():
                    l = procesar_lectura_iot(dispositivo=eq.dispositivo_iot or f"SIM-{eq.codigo}", equipo_codigo=eq.codigo,
                                             variable=var, valor=valor_simulado(mn, mx, o["fuera"], rnd, var),
                                             origen=LecturaIoT.Origen.SIMULADO)
                    total += 1
                    alertas += l.fuera_de_rango
            if o["intervalo"] and ronda < o["rondas"] - 1:
                time.sleep(o["intervalo"])
        self.stdout.write(self.style.SUCCESS(f"{total} lecturas simuladas ({alertas} fuera de rango)."))
