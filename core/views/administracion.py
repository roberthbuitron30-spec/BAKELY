"""Módulos 6 (Talento humano) y 7 (Contabilidad), trazabilidad interna y analítica."""
from datetime import datetime, time

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..forms import UsuarioPlantaForm
from ..models import AsientoContable, CuentaContable, EmpaqueLogistico, Modulo, Nivel, RegistroAuditoria
from ..permissions import MATRIZ_ROLES, modulo_requerido, personal_planta_requerido, puede
from ..services import analitica, contabilidad as conta, trazabilidad as traz
from ..services.auditoria import auditar, diff_campos, snapshot

User = get_user_model()


def _rango(request):
    tz = timezone.get_current_timezone()
    d = request.GET.get("desde")
    h = request.GET.get("hasta")
    desde = timezone.make_aware(datetime.combine(datetime.fromisoformat(d).date(), time.min), tz) if d else None
    hasta = timezone.make_aware(datetime.combine(datetime.fromisoformat(h).date(), time.max), tz) if h else None
    return desde, hasta


# ---------------------------------------------------------------- 6 · Talento humano
@modulo_requerido(Modulo.TALENTO)
def usuarios(request):
    qs = User.objects.select_related("perfil").prefetch_related("perfil__permisos").order_by("perfil__rol", "username")
    panel = analitica.talento()
    filas_matriz = [{"rol": r.label, "niveles": [MATRIZ_ROLES[r].get(m, 0) for m in Modulo.values]}
                    for r in MATRIZ_ROLES]
    return render(request, "planta/usuarios.html", {
        "usuarios": qs, "sesiones": RegistroAuditoria.objects.filter(accion__in=["LOGIN", "LOGOUT", "LOGIN_KO"])[:25],
        "modulos": Modulo.choices, "matriz": filas_matriz, "kpis": panel["indicadores"],
        "por_usuario": panel["por_usuario"], "puede_editar": puede(request.user, Modulo.TALENTO, Nivel.MODIFICAR),
        "denegados": RegistroAuditoria.objects.filter(accion="DENEGADO")[:15]})


@modulo_requerido(Modulo.TALENTO, escritura=Nivel.MODIFICAR)
def usuario_editar(request, pk=None):
    if request.method == "GET" and not puede(request.user, Modulo.TALENTO, Nivel.MODIFICAR):
        return redirect("core:usuarios")
    instancia = get_object_or_404(User, pk=pk) if pk else None
    form = UsuarioPlantaForm(request.POST or None, instance=instancia)
    if request.method == "POST" and form.is_valid():
        antes = snapshot(instancia.perfil) if instancia and hasattr(instancia, "perfil") else {}
        permisos_antes = {p.modulo: p.nivel for p in instancia.perfil.permisos.all()} if instancia else {}
        user = form.save(otorgado_por=request.user)
        user.refresh_from_db()
        cambios = diff_campos(antes, snapshot(user.perfil))
        cambios.pop("id", None)
        permisos_despues = {p.modulo: p.nivel for p in user.perfil.permisos.all()}
        if permisos_antes != permisos_despues:
            cambios["permisos"] = [permisos_antes, permisos_despues]
        auditar(request.user, "EDITAR" if instancia else "CREAR", user.perfil, cambios=cambios, modulo=Modulo.TALENTO,
                detalle="Gestión de usuarios" + (" · contraseña cambiada" if form.cleaned_data.get("password1") else ""))
        messages.success(request, f"Usuario {user.username} guardado.")
        return redirect("core:usuarios")
    return render(request, "planta/usuario_form.html", {"form": form, "instancia": instancia})


@require_POST
@modulo_requerido(Modulo.TALENTO, escritura=Nivel.MODIFICAR)
def usuario_toggle_estacion(request, pk):
    u = get_object_or_404(User.objects.select_related("perfil"), pk=pk)
    if u == request.user:
        messages.error(request, "No puede desactivarse a sí mismo.")
        return redirect("core:usuarios")
    u.perfil.estacion_activa = not u.perfil.estacion_activa
    u.perfil.save(update_fields=["estacion_activa"])
    auditar(request.user, "EDITAR", u.perfil, cambios={"estacion_activa": [not u.perfil.estacion_activa,
                                                                           u.perfil.estacion_activa]},
            modulo=Modulo.TALENTO)
    return redirect("core:usuarios")


# ---------------------------------------------------------------- 7 · Contabilidad
@modulo_requerido(Modulo.CONTABILIDAD)
def contabilidad(request):
    desde, hasta = _rango(request)
    qs = AsientoContable.objects.filter(anulado=False).prefetch_related("lineas__cuenta")
    if request.GET.get("origen"):
        qs = qs.filter(origen=request.GET["origen"])
    if desde:
        qs = qs.filter(fecha__gte=desde)
    if hasta:
        qs = qs.filter(fecha__lte=hasta)
    return render(request, "planta/contabilidad.html", {
        "asientos": qs[:60], "origenes": AsientoContable.Origen.choices, "origen_sel": request.GET.get("origen"),
        "balance": conta.balance_comprobacion(desde, hasta), "resultados": conta.estado_resultados(desde, hasta),
        "conciliacion": conta.conciliacion_inventario(), "cuentas": CuentaContable.objects.filter(acepta_movimiento=True),
        "desde": request.GET.get("desde", ""), "hasta": request.GET.get("hasta", "")})


@modulo_requerido(Modulo.CONTABILIDAD)
def libro_mayor(request, codigo):
    desde, hasta = _rango(request)
    return render(request, "planta/libro_mayor.html", {"mayor": conta.libro_mayor(codigo, desde, hasta)})


# ---------------------------------------------------------------- Trazabilidad interna y red
@modulo_requerido(Modulo.TRAZABILIDAD)
def trazabilidad_interna(request):
    codigo = (request.GET.get("codigo") or "").strip()
    ctx = {"codigo": codigo, "red": traz.red_distribucion()}
    if codigo:
        r = traz.resolver_codigo(codigo)
        ctx["resultado"] = r
        lote = r.get("lote")
        if r["tipo"] == "itf14":
            ctx["lotes_itf"] = EmpaqueLogistico.objects.filter(presentacion=r["objeto"]) \
                .values("lote__codigo", "lote__estado").distinct()
        if lote:
            ctx["atras"] = traz.trazabilidad_atras(lote)
            ctx["adelante"] = traz.trazabilidad_adelante(lote)
            ctx["lote"] = lote
    return render(request, "planta/trazabilidad.html", ctx)


# ---------------------------------------------------------------- Analítica
@personal_planta_requerido
def analitica_panel(request):
    desde, hasta = _rango(request)
    paneles = []
    for codigo, nombre in Modulo.choices:
        if codigo in analitica.PANELES and puede(request.user, codigo, Nivel.VER):
            paneles.append({"codigo": codigo, "nombre": nombre, "datos": analitica.PANELES[codigo](desde, hasta)})
    sel = request.GET.get("modulo")
    if sel:
        paneles = [p for p in paneles if p["codigo"] == sel] or paneles
    return render(request, "planta/analitica.html", {"paneles": paneles, "sel": sel,
                                                     "desde": request.GET.get("desde", ""),
                                                     "hasta": request.GET.get("hasta", "")})
