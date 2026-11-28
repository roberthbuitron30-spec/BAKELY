from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .models import (
    Cliente, CorteDestilacion, Despacho, Destino, Estacion, Lote, Modulo, MovimientoKardex, Nivel, OrdenProduccion,
    PerfilUsuario, PresentacionLogistica, Producto, Proveedor, Reclamo, RegistroEtapa, Rol, UbicacionWMS, Vehiculo,
)

User = get_user_model()


class GlassMixin:
    """Aplica las clases del tema y permite bloquear el formulario (vista con candado)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for f in self.fields.values():
            w = f.widget
            if isinstance(w, forms.CheckboxInput):
                css = "form-check-input"
            elif isinstance(w, (forms.Select, forms.SelectMultiple)):
                css = "form-select glass-input"
            else:
                css = "form-control glass-input"
            w.attrs.setdefault("class", css)

    def bloquear(self):
        for f in self.fields.values():
            f.disabled = True
        return self


def lotes_con_stock(**filtros):
    return (Lote.objects.filter(existencias__cantidad__gt=0, **filtros).distinct().select_related("producto")
            .order_by("producto__codigo", "fecha_caducidad"))


# ------------------------------------------------------------------ Producción / eBR
class RegistroEtapaForm(GlassMixin, forms.ModelForm):
    variables_texto = forms.CharField(
        label="Variables medidas", required=False, help_text="Una por línea: clave = valor (p. ej. ph = 3.9)",
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "temp_secado_c = 48\nhumedad_final_pct = 11.4"}))

    class Meta:
        model = RegistroEtapa
        fields = ["estacion", "etapa", "control", "equipo", "lote", "cantidad_entrada", "cantidad_salida", "merma",
                  "observaciones"]
        widgets = {"observaciones": forms.Textarea(attrs={"rows": 2})}
        labels = {"estacion": "Estación", "cantidad_entrada": "Cantidad de entrada",
                  "cantidad_salida": "Cantidad de salida", "control": "Punto de control"}

    def clean_variables_texto(self):
        out = {}
        for linea in (self.cleaned_data.get("variables_texto") or "").splitlines():
            if not linea.strip():
                continue
            if "=" not in linea:
                raise forms.ValidationError(f"Línea inválida: «{linea}». Use clave = valor.")
            k, v = [x.strip() for x in linea.split("=", 1)]
            try:
                out[k] = float(v.replace(",", "."))
            except ValueError:
                out[k] = v
        return out


class CorteDestilacionForm(GlassMixin, forms.ModelForm):
    class Meta:
        model = CorteDestilacion
        exclude = ["registro", "curva_termica"]
        labels = {"cabezas_l": "Cabezas (L)", "abv_cabezas": "ABV cabezas (%)", "corazon_l": "Corazón (L)",
                  "abv_corazon": "ABV corazón (%)", "colas_l": "Colas (L)", "abv_colas": "ABV colas (%)",
                  "temp_vapor_corte_cabeza_c": "Vapor al corte de cabeza (°C)",
                  "temp_vapor_corte_cola_c": "Vapor al corte de cola (°C)"}


class OrdenProduccionForm(GlassMixin, forms.ModelForm):
    class Meta:
        model = OrdenProduccion
        fields = ["producto", "cantidad_planificada", "fecha_planificada", "fecha_fin_planificada", "equipo",
                  "responsable", "observaciones"]
        widgets = {"fecha_planificada": forms.DateInput(attrs={"type": "date"}),
                   "fecha_fin_planificada": forms.DateInput(attrs={"type": "date"}),
                   "observaciones": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["producto"].queryset = Producto.objects.filter(categoria__tipo="PT", activo=True)
        self.fields["responsable"].queryset = User.objects.filter(perfil__rol__in=[Rol.OPERARIO, Rol.ADMIN])


class ConsumoForm(GlassMixin, forms.Form):
    lote = forms.ModelChoiceField(queryset=Lote.objects.none(), label="Lote de insumo (liberado)")
    cantidad = forms.DecimalField(min_value=0.001, max_digits=12, decimal_places=3)

    def __init__(self, *args, orden=None, **kwargs):
        super().__init__(*args, **kwargs)
        insumos = orden.producto.receta.values_list("insumo", flat=True) if orden else []
        qs = lotes_con_stock(estado="LIBERADO", tipo__in=["MP", "INT"])
        self.fields["lote"].queryset = qs.filter(producto__in=insumos) if insumos else qs
        self.fields["lote"].widget.attrs["class"] = "form-select glass-input"


class ProduccionForm(GlassMixin, forms.Form):
    cantidad = forms.DecimalField(min_value=0.001, max_digits=12, decimal_places=3, label="Cantidad producida")
    ubicacion = forms.ModelChoiceField(queryset=UbicacionWMS.objects.filter(activa=True), label="Ubicación de ingreso")
    crear_unidades = forms.BooleanField(required=False, label="Serializar unidades (un QR por botella o saco)")
    cerrar = forms.BooleanField(required=False, label="Cerrar la orden con esta entrega")


class CajasForm(GlassMixin, forms.Form):
    presentacion = forms.ModelChoiceField(queryset=PresentacionLogistica.objects.none(), label="Presentación ITF-14")
    cantidad_cajas = forms.IntegerField(min_value=1, required=False, label="Cajas (vacío = todas las posibles)")

    def __init__(self, *args, lote=None, **kwargs):
        super().__init__(*args, **kwargs)
        if lote:
            self.fields["presentacion"].queryset = PresentacionLogistica.objects.filter(producto=lote.producto)
        self.fields["presentacion"].widget.attrs["class"] = "form-select glass-input"


# ------------------------------------------------------------------ Inventarios
class MovimientoForm(GlassMixin, forms.Form):
    """Movimientos manuales permitidos desde el WMS (los demás nacen de su documento de origen)."""
    TIPOS = [(MovimientoKardex.Tipo.TRANSFERENCIA, "Transferencia interna"),
             (MovimientoKardex.Tipo.MERMA, "Merma"),
             (MovimientoKardex.Tipo.AJUSTE, "Ajuste autorizado (sin conteo)")]
    tipo = forms.ChoiceField(choices=TIPOS)
    lote = forms.ModelChoiceField(queryset=Lote.objects.none())
    cantidad = forms.DecimalField(min_value=0.001, max_digits=12, decimal_places=3)
    ubicacion_origen = forms.ModelChoiceField(queryset=UbicacionWMS.objects.filter(activa=True), required=False,
                                              label="Ubicación de origen")
    ubicacion_destino = forms.ModelChoiceField(queryset=UbicacionWMS.objects.filter(activa=True), required=False,
                                               label="Ubicación de destino")
    motivo_merma = forms.ChoiceField(choices=[("", "—")] + list(MovimientoKardex.MotivoMerma.choices), required=False,
                                     label="Motivo de merma")
    referencia = forms.CharField(max_length=80, required=False, help_text="Obligatoria en ajustes.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lote"].queryset = lotes_con_stock()
        self.fields["lote"].widget.attrs["class"] = "form-select glass-input"


class ConteoForm(GlassMixin, forms.Form):
    lote = forms.ModelChoiceField(queryset=Lote.objects.none())
    ubicacion = forms.ModelChoiceField(queryset=UbicacionWMS.objects.filter(activa=True), label="Ubicación")
    cantidad_fisica = forms.DecimalField(min_value=0, max_digits=12, decimal_places=3, label="Cantidad contada")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lote"].queryset = lotes_con_stock()
        self.fields["lote"].widget.attrs["class"] = "form-select glass-input"


# ------------------------------------------------------------------ Abastecimiento
class OrdenCompraForm(GlassMixin, forms.Form):
    proveedor = forms.ModelChoiceField(queryset=Proveedor.objects.filter(activo=True))
    fecha_entrega_prometida = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}),
                                              label="Entrega prometida")
    origen = forms.CharField(max_length=120, required=False, label="Motivo de la compra")
    observaciones = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean_fecha_entrega_prometida(self):
        f = self.cleaned_data["fecha_entrega_prometida"]
        if f < timezone.localdate():
            raise forms.ValidationError("La fecha prometida no puede estar en el pasado.")
        return f


class LineaCompraForm(GlassMixin, forms.Form):
    producto = forms.ModelChoiceField(queryset=Producto.objects.filter(categoria__tipo__in=["MP", "INS", "EMP"],
                                                                       activo=True), required=False)
    cantidad = forms.DecimalField(min_value=0.001, max_digits=12, decimal_places=3, required=False)
    costo_unitario = forms.DecimalField(min_value=0, max_digits=12, decimal_places=4, required=False,
                                        label="Costo unitario (USD)")


LineasCompraFormSet = forms.formset_factory(LineaCompraForm, extra=4, max_num=10)


class RecepcionForm(GlassMixin, forms.Form):
    cantidad_recibida = forms.DecimalField(min_value=0.001, max_digits=12, decimal_places=3, label="Llegó")
    cantidad_rechazada = forms.DecimalField(min_value=0, max_digits=12, decimal_places=3, initial=0, label="Rechazado")
    ubicacion = forms.ModelChoiceField(queryset=UbicacionWMS.objects.filter(activa=True))
    humedad_pct = forms.DecimalField(required=False, max_digits=5, decimal_places=2, label="Humedad (%)")
    impurezas_pct = forms.DecimalField(required=False, max_digits=5, decimal_places=2, label="Impurezas (%)")
    materia_seca_pct = forms.DecimalField(required=False, max_digits=5, decimal_places=2, label="Materia seca (%)")
    fecha_caducidad = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    observaciones = forms.CharField(required=False, max_length=200)

    def inspeccion(self):
        return {k: float(self.cleaned_data[k]) for k in ("humedad_pct", "impurezas_pct", "materia_seca_pct")
                if self.cleaned_data.get(k) is not None}


# ------------------------------------------------------------------ Ventas
class PedidoForm(GlassMixin, forms.Form):
    cliente = forms.ModelChoiceField(queryset=Cliente.objects.filter(activo=True))
    destino = forms.ModelChoiceField(queryset=Destino.objects.filter(activo=True), required=False)
    canal = forms.ChoiceField(choices=[("", "Canal del cliente")] + list(Cliente._meta.get_field("canal").choices),
                              required=False)
    fecha_requerida = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    prioridad = forms.TypedChoiceField(choices=[(1, "Urgente"), (2, "Normal"), (3, "Baja")], coerce=int, initial=2)


class LineaPedidoForm(GlassMixin, forms.Form):
    producto = forms.ModelChoiceField(queryset=Producto.objects.filter(categoria__tipo="PT", activo=True), required=False)
    cantidad = forms.IntegerField(min_value=1, required=False)


LineasPedidoFormSet = forms.formset_factory(LineaPedidoForm, extra=4, max_num=10)


class ReclamoForm(GlassMixin, forms.ModelForm):
    class Meta:
        model = Reclamo
        fields = ["tipo", "cliente", "pedido", "lote", "descripcion", "cantidad_devuelta"]
        widgets = {"descripcion": forms.Textarea(attrs={"rows": 3})}


class CheckoutForm(GlassMixin, forms.Form):
    nombre = forms.CharField(max_length=120)
    email = forms.EmailField()
    telefono = forms.CharField(max_length=20, required=False, label="Teléfono")
    direccion = forms.CharField(max_length=200, label="Dirección de entrega")
    declara_mayor_edad = forms.BooleanField(required=False,
                                            label="Declaro ser mayor de 18 años (obligatorio si compro bebidas alcohólicas)")


# ------------------------------------------------------------------ Distribución
class DespachoForm(GlassMixin, forms.Form):
    destino = forms.ModelChoiceField(queryset=Destino.objects.filter(activo=True))
    fecha_programada = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    vehiculo = forms.ModelChoiceField(queryset=Vehiculo.objects.filter(activo=True), required=False)
    conductor = forms.CharField(max_length=120, required=False)
    guia_remision = forms.CharField(max_length=30, required=False, label="Guía de remisión")
    prioridad = forms.TypedChoiceField(choices=[(1, "Urgente"), (2, "Normal"), (3, "Baja")], coerce=int, initial=2)


class EntregaForm(GlassMixin, forms.Form):
    resultado = forms.ChoiceField(choices=Despacho.Resultado.choices)
    recibido_por = forms.CharField(max_length=120, required=False)
    costo_logistico = forms.DecimalField(required=False, min_value=0, max_digits=10, decimal_places=2,
                                         label="Costo logístico (USD)")
    distancia_km = forms.DecimalField(required=False, min_value=0, max_digits=8, decimal_places=1,
                                      label="Distancia recorrida (km)")
    observaciones = forms.CharField(required=False, max_length=200)


# ------------------------------------------------------------------ Talento humano
class UsuarioPlantaForm(GlassMixin, forms.ModelForm):
    rol = forms.ChoiceField(choices=Rol.choices)
    estacion = forms.ChoiceField(choices=[("", "— Sin estación —")] + list(Estacion.choices), required=False,
                                 label="Estación asignada")
    estacion_activa = forms.BooleanField(required=False, initial=True, label="Puede registrar (no solo consultar)")
    cargo = forms.CharField(max_length=80, required=False)
    codigo_empleado = forms.CharField(max_length=20, required=False, label="Código de empleado")
    cedula = forms.CharField(max_length=13, required=False, label="Cédula")
    password1 = forms.CharField(label="Contraseña", widget=forms.PasswordInput, required=False)
    password2 = forms.CharField(label="Confirmar contraseña", widget=forms.PasswordInput, required=False)

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "email", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        perfil = getattr(self.instance, "perfil", None) if self.instance.pk else None
        for m in Modulo:
            self.fields[f"mod_{m.value}"] = forms.TypedChoiceField(
                label=m.label, required=False, coerce=int, empty_value=None,
                choices=[("", "Según rol")] + [(n.value, n.label) for n in Nivel],
                widget=forms.Select(attrs={"class": "form-select glass-input"}))
        if perfil:
            for f in ("rol", "estacion", "estacion_activa", "codigo_empleado", "cedula", "cargo"):
                self.fields[f].initial = getattr(perfil, f)
            for p in perfil.permisos.all():
                self.fields[f"mod_{p.modulo}"].initial = p.nivel
        else:
            self.fields["password1"].required = self.fields["password2"].required = True

    def campos_modulo(self):
        return [self[f"mod_{m.value}"] for m in Modulo]

    def campos_base(self):
        return [self[n] for n in self.fields if not n.startswith("mod_")]

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 or p2:
            if p1 != p2:
                self.add_error("password2", "Las contraseñas no coinciden.")
            else:
                validate_password(p1, self.instance)
        if data.get("rol") == Rol.OPERARIO and not data.get("estacion"):
            self.add_error("estacion", "Asigne una estación al operario.")
        return data

    def save(self, commit=True, otorgado_por=None):
        from .models import PermisoModulo
        user = super().save(commit=False)
        if self.cleaned_data.get("password1"):
            user.set_password(self.cleaned_data["password1"])
        user.is_staff = self.cleaned_data["rol"] == Rol.ADMIN
        user.save()
        perfil, _ = PerfilUsuario.objects.get_or_create(usuario=user)
        for f in ("rol", "estacion", "estacion_activa", "codigo_empleado", "cedula", "cargo"):
            setattr(perfil, f, self.cleaned_data.get(f) or ("" if f != "estacion_activa" else False))
        if self.cleaned_data.get("password1"):
            perfil.ultimo_cambio_clave = timezone.now()
        perfil.save()
        for m in Modulo:
            nivel = self.cleaned_data.get(f"mod_{m.value}")
            if nivel is None:
                PermisoModulo.objects.filter(perfil=perfil, modulo=m.value).delete()
            else:
                PermisoModulo.objects.update_or_create(perfil=perfil, modulo=m.value,
                                                       defaults={"nivel": nivel, "otorgado_por": otorgado_por})
        return user
