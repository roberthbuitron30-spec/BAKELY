"""
Punto de entrada de los asistentes. La conversación (y su historial) es la misma para texto y voz:
el navegador transcribe la voz y envía el texto con canal=VOZ; la respuesta trae `voz` para leerla.
"""
from django.core.exceptions import PermissionDenied

from ..models import ConversacionChat, MensajeChat, Modulo, Nivel
from ..permissions import es_personal_planta, puede
from .bots import BOTS

MODULOS_CHAT = list(BOTS)


def obtener_conversacion(modulo, user, session_key):
    if user and user.is_authenticated:
        conv = ConversacionChat.objects.filter(modulo=modulo, usuario=user).first()
        return conv or ConversacionChat.objects.create(modulo=modulo, usuario=user)
    conv = ConversacionChat.objects.filter(modulo=modulo, usuario__isnull=True, session_key=session_key).first()
    return conv or ConversacionChat.objects.create(modulo=modulo, session_key=session_key or "")


def verificar_acceso(modulo, user):
    if modulo not in BOTS:
        raise PermissionDenied("Asistente desconocido.")
    if modulo == "CLIENTE":
        return
    if not (user and user.is_authenticated and es_personal_planta(user) and puede(user, modulo, Nivel.VER)):
        raise PermissionDenied(f"Necesita acceso al módulo {Modulo(modulo).label}.")


def procesar_mensaje(modulo, texto, user, session_key="", canal="TEXTO"):
    verificar_acceso(modulo, user)
    texto = (texto or "").strip()[:1000]
    conv = obtener_conversacion(modulo, user, session_key)
    MensajeChat.objects.create(conversacion=conv, autor="USUARIO", canal="VOZ" if canal == "VOZ" else "TEXTO",
                               texto=texto)
    if not texto:
        r = BOTS[modulo](user).ayuda()
    else:
        r = BOTS[modulo](user).responder(texto, conv)
    datos = {k: r.get(k) for k in ("tabla", "enlaces", "pendiente", "datos")}
    MensajeChat.objects.create(conversacion=conv, autor="ASIST", texto=r["texto"], intencion=r.get("intencion", ""),
                               datos=datos)
    conv.save(update_fields=["actualizada"])
    return {**r, "conversacion": conv.pk}


def historial(modulo, user, session_key="", limite=40):
    verificar_acceso(modulo, user)
    conv = obtener_conversacion(modulo, user, session_key)
    mensajes = list(conv.mensajes.order_by("-creado", "-id")[:limite])[::-1]
    return [{"autor": m.autor, "canal": m.canal, "texto": m.texto, "creado": m.creado.isoformat(),
             **(m.datos or {})} for m in mensajes]


def reiniciar(modulo, user, session_key=""):
    verificar_acceso(modulo, user)
    conv = obtener_conversacion(modulo, user, session_key)
    conv.mensajes.all().delete()
    conv.accion_pendiente = None
    conv.save(update_fields=["accion_pendiente"])
