"""Endpoints JSON de los asistentes (usados por static/js/asistente.js con sesión y CSRF)."""
import json

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from .. import chat


def _session_key(request):
    if not request.session.session_key:
        request.session.save()
    return request.session.session_key


@require_POST
def asistente_api(request, modulo):
    try:
        cuerpo = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "JSON inválido"}, status=400)
    try:
        r = chat.procesar_mensaje(modulo.upper(), cuerpo.get("texto", ""), request.user, _session_key(request),
                                  canal=cuerpo.get("canal", "TEXTO"))
    except PermissionDenied as e:
        return JsonResponse({"error": str(e)}, status=403)
    return JsonResponse(r)


@require_GET
def asistente_historial(request, modulo):
    try:
        return JsonResponse({"mensajes": chat.historial(modulo.upper(), request.user, _session_key(request))})
    except PermissionDenied as e:
        return JsonResponse({"error": str(e)}, status=403)


@require_POST
def asistente_reiniciar(request, modulo):
    try:
        chat.reiniciar(modulo.upper(), request.user, _session_key(request))
    except PermissionDenied as e:
        return JsonResponse({"error": str(e)}, status=403)
    return JsonResponse({"ok": True})
