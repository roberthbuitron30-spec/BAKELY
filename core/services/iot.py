"""
Lecturas de proceso (IoT, manuales o simuladas).

Estado verificado: el endpoint HTTP y el puente MQTT están probados con lecturas simuladas.
Ningún dispositivo físico se ha conectado y comprobado desde este código: un equipo solo cuenta
como «sensor verificado» cuando alguien lo marca así tras compararlo con un instrumento.
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from ..models import Equipo, LecturaIoT

VARIABLE_ALIAS = {
    "temperatura": "TEMP", "temp": "TEMP", "ph": "PH", "brix": "BRIX", "grados brix": "BRIX", "densidad": "DENS",
    "abv": "ABV", "alcohol": "ABV", "grado alcoholico": "ABV", "temp_vapor": "TVAP", "vapor": "TVAP",
    "temperatura de vapor": "TVAP", "humedad": "HUM", "nivel": "NIVEL", "presion": "PRES",
}


# Rangos físicamente posibles (no de especificación): fuera de ellos la lectura es un error del sensor o de dictado.
RANGO_FISICO = {"TEMP": (-30, 250), "TVAP": (0, 150), "PH": (0, 14), "BRIX": (0, 85), "DENS": (0.5, 2),
                "ABV": (0, 100), "HUM": (0, 100), "NIVEL": (0, 100000), "PRES": (0, 50)}


def validar_rango_fisico(variable, valor):
    lo, hi = RANGO_FISICO.get(variable, (None, None))
    if lo is not None and not (Decimal(str(lo)) <= Decimal(str(valor)) <= Decimal(str(hi))):
        raise ValidationError(f"{variable} = {valor} no es un valor físicamente posible ({lo} a {hi}).")


def normalizar_variable(variable):
    v = str(variable).strip().lower()
    return VARIABLE_ALIAS.get(v, v.upper())


def procesar_lectura_iot(*, dispositivo, variable, valor, timestamp=None, equipo_codigo=None,
                         origen=LecturaIoT.Origen.DISPOSITIVO, usuario=None):
    variable = normalizar_variable(variable)
    if variable not in LecturaIoT.Variable.values:
        raise ValidationError(f"Variable desconocida: {variable}")
    filtro = {"codigo__iexact": equipo_codigo} if equipo_codigo else {"dispositivo_iot": dispositivo}
    equipo = Equipo.objects.filter(**filtro).first()
    if not equipo:
        raise ValidationError(f"No hay equipo asociado a {equipo_codigo or dispositivo}.")
    valor = Decimal(str(valor))
    validar_rango_fisico(variable, valor)
    orden_activa = equipo.ordenes.filter(estado="PROC").order_by("-fecha_inicio").first()
    fuera = equipo.fuera_de_rango(variable, valor)
    lectura = LecturaIoT.objects.create(
        equipo=equipo, orden=orden_activa, variable=variable, valor=valor, dispositivo=dispositivo or equipo.dispositivo_iot,
        timestamp=timestamp or timezone.now(), fuera_de_rango=fuera, origen=origen, registrado_por=usuario)
    nuevo = None
    if fuera and equipo.estado == Equipo.EstadoEquipo.OPERANDO:
        nuevo = Equipo.EstadoEquipo.ALERTA
    elif not fuera and equipo.estado == Equipo.EstadoEquipo.ALERTA:
        sigue = any((l := equipo.ultima_lectura(v)) and l.fuera_de_rango for v in equipo.limites.keys() if v != variable)
        if not sigue:
            nuevo = Equipo.EstadoEquipo.OPERANDO
    if variable == "NIVEL":
        Equipo.objects.filter(pk=equipo.pk).update(nivel_actual=valor)
    if nuevo:
        Equipo.objects.filter(pk=equipo.pk).update(estado=nuevo)
    return lectura
