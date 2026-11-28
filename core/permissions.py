"""
BAKELY · Seguridad: permisos por módulo + regla de estación

Dos capas que se aplican juntas:

1. Nivel por módulo (VER < CREAR < MODIFICAR < AUTORIZAR). Sale de la matriz del rol y puede
   sobrescribirse por usuario con PermisoModulo (pantalla Talento humano).
2. Estación: dentro de Producción, Inventarios y Distribución, un operario solo escribe datos
   de su estación (regla heredada de v1). Compras escribe Recepción; Logística escribe Almacén.

El administrador tiene AUTORIZAR en todo y edita cualquier estación (sus sobrescrituras quedan
marcadas en la bitácora). El cliente no entra al terminal.

Se expone igual para funciones, decoradores de vistas HTML, mixins y permisos DRF.
"""
from functools import wraps

from django.contrib.auth.mixins import AccessMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from rest_framework import permissions

from .models import Estacion, Modulo, Nivel, Rol

M, N = Modulo, Nivel

# Matriz por rol. Módulos ausentes = sin acceso.
MATRIZ_ROLES = {
    Rol.ADMIN: {m: N.AUTORIZAR for m in M.values},
    Rol.OPERARIO: {M.ABASTECIMIENTO: N.VER, M.PRODUCCION: N.MODIFICAR, M.INVENTARIOS: N.MODIFICAR,
                   M.DISTRIBUCION: N.MODIFICAR, M.VENTAS: N.VER, M.TRAZABILIDAD: N.VER},
    Rol.COMPRAS: {M.ABASTECIMIENTO: N.AUTORIZAR, M.INVENTARIOS: N.CREAR, M.PRODUCCION: N.VER,
                  M.VENTAS: N.VER, M.DISTRIBUCION: N.VER, M.CONTABILIDAD: N.VER, M.TRAZABILIDAD: N.VER},
    Rol.COMERCIAL: {M.VENTAS: N.AUTORIZAR, M.DISTRIBUCION: N.VER, M.INVENTARIOS: N.VER, M.PRODUCCION: N.VER,
                    M.CONTABILIDAD: N.VER, M.TRAZABILIDAD: N.VER},
    Rol.LOGISTICA: {M.DISTRIBUCION: N.AUTORIZAR, M.INVENTARIOS: N.MODIFICAR, M.VENTAS: N.VER,
                    M.PRODUCCION: N.VER, M.TRAZABILIDAD: N.VER},
    Rol.CONTADOR: {M.CONTABILIDAD: N.AUTORIZAR, M.ABASTECIMIENTO: N.VER, M.PRODUCCION: N.VER,
                   M.INVENTARIOS: N.VER, M.DISTRIBUCION: N.VER, M.VENTAS: N.VER, M.TALENTO: N.VER,
                   M.TRAZABILIDAD: N.VER},
    Rol.CLIENTE: {},
}

# Estaciones que puede escribir cada rol no operario (además de su nivel de módulo).
ROL_ESTACIONES = {
    Rol.COMPRAS: {Estacion.RECEPCION},
    Rol.LOGISTICA: {Estacion.ALMACEN},
}


# --------------------------------------------------------------------------- núcleo
def perfil_de(user):
    return getattr(user, "perfil", None) if user and user.is_authenticated else None


def rol_de(user):
    if not user or not user.is_authenticated:
        return None
    if user.is_superuser:
        return Rol.ADMIN
    p = perfil_de(user)
    return p.rol if p else Rol.CLIENTE


def es_admin(user):
    return rol_de(user) == Rol.ADMIN


def es_personal_planta(user):
    """Cualquier usuario interno (todo rol salvo cliente)."""
    r = rol_de(user)
    return r is not None and r != Rol.CLIENTE


def estacion_de(user):
    p = perfil_de(user)
    if p and p.rol == Rol.OPERARIO and p.estacion_activa:
        return p.estacion
    return None


def _activo(user):
    p = perfil_de(user)
    return user.is_superuser or (p is not None and p.estacion_activa)


def nivel(user, modulo):
    """Nivel efectivo del usuario en el módulo. Un usuario desactivado baja a VER."""
    r = rol_de(user)
    if r is None:
        return N.NINGUNO
    if r == Rol.ADMIN:
        return N.AUTORIZAR
    p = perfil_de(user)
    override = None
    if p is not None:
        override = next((x.nivel for x in p.permisos.all() if x.modulo == modulo), None)
    valor = override if override is not None else MATRIZ_ROLES.get(r, {}).get(modulo, N.NINGUNO)
    if not _activo(user) and valor > N.VER:
        return N.VER
    return N(valor)


def puede(user, modulo, requerido=N.VER):
    return nivel(user, modulo) >= requerido


def mapa_modulos(user):
    """{modulo: nivel} para la navegación y los candados."""
    return {m: int(nivel(user, m)) for m in M.values}


def puede_editar_estacion(user, estacion):
    """Regla de estación (v1 + roles nuevos)."""
    if es_admin(user):
        return True
    if not estacion:
        return False
    r = rol_de(user)
    if r == Rol.OPERARIO:
        return estacion_de(user) == estacion
    return _activo(user) and estacion in ROL_ESTACIONES.get(r, set())


def estacion_objeto(obj):
    return getattr(obj, "estacion_responsable", None)


def puede_editar(user, obj):
    return puede_editar_estacion(user, estacion_objeto(obj))


def mapa_permisos(user):
    """{ESTACION: bool} para los candados del tablero de planta."""
    return {e.value: puede_editar_estacion(user, e.value) for e in Estacion}


def exigir(user, modulo, requerido, detalle=""):
    """Lanza PermissionDenied (y lo registra) si el usuario no alcanza el nivel."""
    if not puede(user, modulo, requerido):
        _registrar_denegado(user, detalle or f"Requiere {N(requerido).label} en {modulo}", modulo=modulo)
        raise PermissionDenied(f"Necesita permiso «{N(requerido).label}» en {M(modulo).label}.")


def _registrar_denegado(user, detalle, estacion="", modulo=""):
    from .services.auditoria import auditar
    auditar(user, "DENEGADO", detalle=detalle, estacion_objeto=estacion, modulo=modulo)


# --------------------------------------------------------------------------- vistas HTML
def personal_planta_requerido(view):
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/planta/login/?next={request.path}")
        if not es_personal_planta(request.user):
            _registrar_denegado(request.user, f"Cliente intentó acceder a {request.path}")
            raise PermissionDenied("El terminal es exclusivo del personal de la planta.")
        return view(request, *args, **kwargs)
    return _wrapped


def modulo_requerido(modulo, requerido=N.VER, escritura=None):
    """
    Exige `requerido` para GET y `escritura` (o MODIFICAR si no se indica) para POST.
    Uso: @modulo_requerido(Modulo.ABASTECIMIENTO, escritura=Nivel.CREAR)
    """
    escritura = escritura or N.MODIFICAR

    def deco(view):
        @wraps(view)
        @personal_planta_requerido
        def _wrapped(request, *args, **kwargs):
            necesario = escritura if request.method not in ("GET", "HEAD", "OPTIONS") else requerido
            exigir(request.user, modulo, necesario, f"{request.method} {request.path}")
            return view(request, *args, **kwargs)
        return _wrapped
    return deco


def admin_requerido(view):
    @wraps(view)
    @personal_planta_requerido
    def _wrapped(request, *args, **kwargs):
        if not es_admin(request.user):
            _registrar_denegado(request.user, f"Acceso a zona de administración: {request.path}")
            raise PermissionDenied("Solo el Administrador General puede acceder.")
        return view(request, *args, **kwargs)
    return _wrapped


class PersonalPlantaMixin(AccessMixin):
    login_url = "/planta/login/"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not es_personal_planta(request.user):
            raise PermissionDenied("El terminal es exclusivo del personal de la planta.")
        return super().dispatch(request, *args, **kwargs)


# --------------------------------------------------------------------------- DRF
class EsPersonalPlanta(permissions.BasePermission):
    message = "Acceso exclusivo para personal de planta."

    def has_permission(self, request, view):
        return es_personal_planta(request.user)


class EsAdministrador(permissions.BasePermission):
    message = "Acceso exclusivo del Administrador General."

    def has_permission(self, request, view):
        return es_admin(request.user)


class PermisoModuloDRF(permissions.BasePermission):
    """
    La vista declara `modulo` y opcionalmente `nivel_escritura` (CREAR por defecto para POST,
    MODIFICAR para PUT/PATCH/DELETE). Lectura exige VER.
    """
    message = "Su rol no tiene permiso para esta operación en el módulo."

    def has_permission(self, request, view):
        modulo = getattr(view, "modulo", None)
        if not modulo or not es_personal_planta(request.user):
            return False
        if request.method in permissions.SAFE_METHODS:
            return puede(request.user, modulo, N.VER)
        req = N.CREAR if request.method == "POST" else N.MODIFICAR
        req = getattr(view, "nivel_escritura", {}).get(getattr(view, "action", ""), req)
        return puede(request.user, modulo, req)


class LecturaTodosEdicionPorEstacion(permissions.BasePermission):
    """Para recursos de planta: además del módulo, el objeto debe ser de la estación del usuario."""
    message = "Solo lectura: no puede modificar datos de otra estación."

    def has_permission(self, request, view):
        if not PermisoModuloDRF().has_permission(request, view):
            return False
        if request.method in permissions.SAFE_METHODS or es_admin(request.user):
            return True
        if request.method == "POST" and getattr(view, "action", None) == "create":
            fn = getattr(view, "estacion_para_creacion", None)
            return bool(fn) and puede_editar_estacion(request.user, fn(request))
        return True

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return puede_editar(request.user, obj)
