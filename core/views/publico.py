"""Portada, tienda, carrito, visor de trazabilidad pública y login del terminal."""
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..forms import CheckoutForm
from ..models import CorteDestilacion, Linea, Lote, MovimientoKardex, Producto
from ..permissions import es_personal_planta
from ..services import trazabilidad as traz
from ..services import ventas as vtas


def contadores_publicos():
    litros = CorteDestilacion.objects.filter(conforme=True).aggregate(s=Sum("corazon_l"))["s"] or 0
    kg = (MovimientoKardex.objects.filter(tipo="PRODUCCION", lote__producto__linea=Linea.ALMIDON, unidad="kg")
          .aggregate(s=Sum("cantidad"))["s"] or 0)
    lotes = Lote.objects.filter(tipo="PT", estado__in=["LIBERADO", "AGOTADO"]).count()
    return {"litros_destilados": float(litros), "kg_almidon": float(kg), "lotes_certificados": lotes}


def landing(request):
    return render(request, "core/landing.html", {"contadores": contadores_publicos()})


def contadores_json(request):
    return JsonResponse(contadores_publicos())


def catalogo(request):
    base = Producto.objects.filter(publicado_tienda=True, activo=True).select_related("categoria")
    return render(request, "tienda/catalogo.html", {
        "almidones": base.filter(linea=Linea.ALMIDON), "bebidas": base.filter(linea=Linea.BEBIDA),
        "tab": request.GET.get("tab", "almidones")})


def producto_detalle(request, codigo):
    p = get_object_or_404(Producto.objects.select_related("categoria"), codigo=codigo, activo=True)
    if not p.publicado_tienda and not es_personal_planta(request.user):
        raise Http404
    return render(request, "tienda/producto.html", {"p": p, "disponible": p.stock_disponible() > 0})


@require_POST
def carrito_agregar(request, codigo):
    p = get_object_or_404(Producto, codigo=codigo, publicado_tienda=True, activo=True)
    try:
        cantidad = max(1, min(int(request.POST.get("cantidad", 1) or 1), 99))
    except ValueError:
        cantidad = 1
    carrito = request.session.get("carrito", {})
    carrito[p.codigo] = carrito.get(p.codigo, 0) + cantidad
    request.session["carrito"] = carrito
    messages.success(request, f"{p.nombre} agregado al carrito.")
    siguiente = request.POST.get("next") or ""
    return redirect(siguiente if siguiente.startswith("/") else "core:carrito")


@require_POST
def carrito_quitar(request, codigo):
    carrito = request.session.get("carrito", {})
    carrito.pop(codigo, None)
    request.session["carrito"] = carrito
    return redirect("core:carrito")


def _items_carrito(request):
    carrito = request.session.get("carrito", {})
    productos = {p.codigo: p for p in Producto.objects.filter(codigo__in=carrito.keys(), publicado_tienda=True)}
    items = [{"p": productos[c], "cantidad": n, "subtotal": productos[c].precio_venta * n}
             for c, n in carrito.items() if c in productos]
    return items, sum((i["subtotal"] for i in items), Decimal("0"))


def carrito(request):
    items, total = _items_carrito(request)
    u = request.user
    form = CheckoutForm(request.POST or None, initial={"nombre": u.get_full_name() if u.is_authenticated else "",
                                                       "email": u.email if u.is_authenticated else ""})
    requiere_edad = any(i["p"].requiere_mayoria_edad for i in items)
    if request.method == "POST" and items and form.is_valid():
        d = form.cleaned_data
        try:
            cliente = vtas.cliente_desde_tienda(nombre=d["nombre"], email=d["email"], telefono=d["telefono"],
                                                direccion=d["direccion"], usuario=u if u.is_authenticated else None)
            pedido = vtas.crear_pedido(u, cliente=cliente, lineas=[(i["p"], i["cantidad"]) for i in items],
                                       direccion=d["direccion"], declara_mayor_edad=d["declara_mayor_edad"],
                                       desde_tienda=True)
        except ValidationError as e:
            form.add_error("declara_mayor_edad" if requiere_edad else None, "; ".join(e.messages))
        else:
            request.session["carrito"] = {}
            messages.success(request, f"Pedido {pedido.codigo} confirmado. Guarda el código: con él y tu correo "
                                      f"puedes consultar el estado en el asistente.")
            return redirect("core:catalogo")
    return render(request, "tienda/carrito.html", {"items": items, "total": total, "form": form,
                                                   "requiere_edad": requiere_edad})


def trazabilidad_buscar(request):
    """Consulta pública: serial, código de lote terminado, QR (token o URL) o caja."""
    codigo = (request.GET.get("codigo") or "").strip()
    if not codigo:
        return render(request, "tienda/trazabilidad.html", {})
    r = traz.resolver_codigo(codigo)
    if r["tipo"] in ("unidad", "empaque", "lote") and r["lote"] and r["lote"].tipo == "PT":
        return redirect("core:trazabilidad_detalle", token=r["objeto"].qr_token)
    if r["tipo"] == "itf14":
        return render(request, "tienda/trazabilidad.html", {"codigo": codigo, "itf14": r["objeto"]})
    if r["tipo"] == "pedido":
        return _pedido_publico(request, codigo, r["objeto"])
    return render(request, "tienda/trazabilidad.html", {"codigo": codigo, "no_encontrado": True,
                                                        "error": r.get("error")})


def _pedido_publico(request, codigo, pedido):
    """
    Un número de pedido no es público: cualquiera podría probar números. Se muestra solo al dueño
    (usuario web que compró) o a quien escriba el correo con el que se hizo el pedido.
    """
    correo = (request.GET.get("correo") or "").strip().lower()
    correos = {c.lower() for c in (pedido.email, getattr(pedido.cliente, "email", "")) if c}
    propio = (request.user.is_authenticated and pedido.usuario_web_id == request.user.pk) or \
             (correo and correo in correos)
    ctx = {"codigo": codigo, "pedido_codigo": pedido.codigo, "pide_correo": not propio,
           "correo_incorrecto": bool(correo) and not propio}
    if propio:
        lotes = (Lote.objects.filter(tipo="PT").filter(
                    Q(movimientos__pedido=pedido, movimientos__tipo="SALIDA")
                    | Q(reservas__detalle_pedido__pedido=pedido, reservas__activa=True))
                 .select_related("producto").distinct())
        ctx.update(pedido=pedido, pedido_lotes=lotes,
                   pedido_despacho=pedido.despachos.order_by("-fecha_programada").first())
    return render(request, "tienda/trazabilidad.html", ctx)


def trazabilidad_detalle(request, token):
    r = traz.resolver_codigo(str(token))
    lote = r.get("lote")
    if not lote or lote.tipo != "PT":
        raise Http404("Código no registrado en BAKELY.")
    from ..serializers import TrazabilidadPublicaSerializer
    return render(request, "tienda/trazabilidad.html", {
        "t": TrazabilidadPublicaSerializer(lote).data, "lote": lote,
        "unidad": r["objeto"] if r["tipo"] == "unidad" else None,
        "caja": r["objeto"] if r["tipo"] == "empaque" else None})


class TerminalLoginView(LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def form_valid(self, form):
        if not es_personal_planta(form.get_user()):
            form.add_error(None, "Esta cuenta no tiene acceso al terminal de planta.")
            return self.form_invalid(form)
        return super().form_valid(form)
