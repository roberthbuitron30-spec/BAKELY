"""
Puente MQTT → BAKELY (alternativa a Node-RED).

Tópico esperado: upec/bakely/<DISPOSITIVO>/<variable>   carga: número  o  {"valor": 3.9, "ts": "..."}
Las lecturas se guardan con origen=DISPOSITIVO.

Estado: la función `procesar_mensaje` está cubierta por pruebas con mensajes simulados.
La conexión a un broker real y a sensores físicos NO se ha verificado; requiere `pip install paho-mqtt`.
"""
import json
from datetime import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.models import LecturaIoT
from core.services.iot import procesar_lectura_iot


def procesar_mensaje(topico: str, carga: bytes):
    """Convierte un mensaje MQTT en LecturaIoT. Devuelve la lectura o lanza ValidationError."""
    partes = topico.strip("/").split("/")
    if len(partes) < 2:
        raise ValidationError(f"Tópico inválido: {topico}")
    dispositivo, variable = partes[-2], partes[-1]
    texto = carga.decode("utf-8", "replace").strip()
    ts = None
    try:
        dato = json.loads(texto)
    except json.JSONDecodeError:
        raise ValidationError(f"Carga no numérica: {texto[:40]}")
    if isinstance(dato, dict):
        valor = dato.get("valor", dato.get("value"))
        if dato.get("ts"):
            ts = datetime.fromisoformat(str(dato["ts"]).replace("Z", "+00:00"))
            if timezone.is_naive(ts):
                ts = timezone.make_aware(ts)
    else:
        valor = dato
    if not isinstance(valor, (int, float)) or isinstance(valor, bool):
        raise ValidationError(f"Valor no numérico en {topico}")
    return procesar_lectura_iot(dispositivo=dispositivo, variable=variable, valor=valor, timestamp=ts,
                                origen=LecturaIoT.Origen.DISPOSITIVO)


class Command(BaseCommand):
    help = "Escucha un broker MQTT y guarda lecturas de proceso (origen DISPOSITIVO)."

    def handle(self, *args, **o):
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            raise CommandError("Instale paho-mqtt: pip install paho-mqtt")
        cfg = settings.BAKELY
        cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

        def on_connect(c, userdata, flags, rc, props=None):
            c.subscribe(cfg["MQTT_TOPIC"])
            self.stdout.write(f"Conectado a {cfg['MQTT_HOST']}:{cfg['MQTT_PORT']} · {cfg['MQTT_TOPIC']}")

        def on_message(c, userdata, msg):
            try:
                l = procesar_mensaje(msg.topic, msg.payload)
                self.stdout.write(f"{l.equipo.codigo} {l.variable}={l.valor}{' ALERTA' if l.fuera_de_rango else ''}")
            except ValidationError as e:
                self.stderr.write(f"{msg.topic}: {'; '.join(e.messages)}")

        cliente.on_connect, cliente.on_message = on_connect, on_message
        cliente.connect(cfg["MQTT_HOST"], cfg["MQTT_PORT"], 60)
        cliente.loop_forever()
