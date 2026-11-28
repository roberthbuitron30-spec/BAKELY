"""Bitácora de auditoría (solo inserción) y utilidades de diff."""
import functools
import threading
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.forms.models import model_to_dict
from django.utils import timezone

from ..middleware import ip_actual
from ..models import RegistroAuditoria

_estado = threading.local()


def atomico(funcion):
    """
    Igual que transaction.atomic, pero los intentos DENEGADOS registrados dentro del servicio
    se escriben al salir de él: si el servicio se revierte por ese mismo rechazo, la bitácora
    conserva el intento (con transaction.atomic a secas el registro se perdería en el rollback).
    """
    @functools.wraps(funcion)
    def envoltura(*args, **kwargs):
        prof = getattr(_estado, "profundidad", 0)
        if prof == 0:
            _estado.pendientes = []
        _estado.profundidad = prof + 1
        try:
            with transaction.atomic():
                return funcion(*args, **kwargs)
        finally:
            _estado.profundidad = prof
            if prof == 0:
                pendientes, _estado.pendientes = _estado.pendientes, []
                for datos in pendientes:
                    RegistroAuditoria.objects.create(**datos)
    return envoltura


def _jsonable(v):
    if isinstance(v, Decimal):
        return str(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if hasattr(v, "pk"):
        return v.pk
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def snapshot(instancia):
    if instancia is None:
        return {}
    return {k: _jsonable(v) for k, v in model_to_dict(instancia).items() if not hasattr(v, "read")}


def diff_campos(antes: dict, despues: dict):
    cambios = {}
    for k in set(antes) | set(despues):
        a, d = _jsonable(antes.get(k)), _jsonable(despues.get(k))
        if a != d:
            cambios[k] = [a, d]
    return cambios


def auditar(user, accion, obj=None, cambios=None, detalle="", estacion_objeto="", modulo=""):
    """Inserta una fila. Marca sobrescritura cuando un admin edita lo registrado por otro usuario."""
    from ..permissions import es_admin, estacion_de, rol_de

    autenticado = bool(user and user.is_authenticated)
    est_obj = estacion_objeto or (getattr(obj, "estacion_responsable", "") if obj is not None else "")
    autor = None
    if obj is not None:
        for campo in ("registrado_por_id", "creado_por_id", "envasado_por_id", "usuario_id", "creada_por_id",
                      "recibido_por_id"):
            if getattr(obj, campo, None):
                autor = getattr(obj, campo)
                break
    sobrescritura = bool(autenticado and accion == "EDITAR" and autor and autor != user.pk and es_admin(user))
    datos = dict(
        usuario=user if autenticado else None,
        username=user.get_username() if autenticado else "sistema",
        rol=(rol_de(user) or "") if autenticado else "",
        estacion_usuario=(estacion_de(user) or "") if autenticado else "",
        accion=accion,
        modelo=obj.__class__.__name__ if obj is not None else "",
        objeto_id=str(getattr(obj, "pk", "") or ""),
        objeto_repr=str(obj)[:200] if obj is not None else "",
        estacion_objeto=est_obj or "",
        cambios=cambios or {},
        sobrescritura_admin=sobrescritura,
        ip=ip_actual(),
        detalle=(detalle or "")[:255],
        modulo=modulo or getattr(obj, "modulo", "") or "",
    )
    if accion == "DENEGADO" and getattr(_estado, "profundidad", 0) > 0:
        _estado.pendientes.append(datos)  # se escribe al salir del servicio, aunque este se revierta
        return None
    return RegistroAuditoria.objects.create(**datos)


def guardar_con_auditoria(user, instancia, campos_nuevos: dict):
    """Aplica cambios verificando la regla de estación y registra el diff."""
    from ..permissions import puede_editar_estacion
    if not puede_editar_estacion(user, getattr(instancia, "estacion_responsable", None)):
        auditar(user, "DENEGADO", instancia, detalle="Edición fuera de la estación asignada")
        raise PermissionDenied("Solo lectura: esta estación no está asignada a su usuario.")
    antes = snapshot(instancia)
    for k, v in campos_nuevos.items():
        setattr(instancia, k, v)
    instancia.full_clean()
    instancia.save()
    cambios = diff_campos(antes, snapshot(instancia))
    if cambios:
        auditar(user, "EDITAR", instancia, cambios=cambios)
    return instancia


def siguiente_codigo(modelo, prefijo, campo="codigo", ancho=4):
    """PREFIJO-AAMM-0001 consecutivo por mes. Llamar dentro de una transacción."""
    base = f"{prefijo}-{timezone.localdate():%y%m}-"
    existentes = (modelo.objects.filter(**{f"{campo}__startswith": base})
                  .values_list(campo, flat=True))
    mayor = 0
    for c in existentes:
        try:
            mayor = max(mayor, int(c.rsplit("-", 1)[1]))
        except (ValueError, IndexError):
            continue
    return f"{base}{mayor + 1:0{ancho}d}"


def crear_con_codigo(modelo, prefijo, campo="codigo", intentos=5, **kwargs):
    """Crea un objeto con código consecutivo, reintentando si otro proceso tomó el mismo número."""
    for _ in range(intentos):
        kwargs[campo] = siguiente_codigo(modelo, prefijo, campo)
        try:
            with transaction.atomic():
                return modelo.objects.create(**kwargs)
        except IntegrityError:
            continue
    raise IntegrityError(f"No se pudo generar un código único para {modelo.__name__}.")
