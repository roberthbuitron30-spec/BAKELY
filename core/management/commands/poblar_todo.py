from decimal import Decimal
import random
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import models, transaction
from django.utils import timezone


class Command(BaseCommand):
    help = 'Pobla datos simulados en los modelos de core (incluyendo IoT, lotes, ordenes y ventas)'

    def add_arguments(self, parser):
        parser.add_argument('--cantidad', type=int, default=5, help='Registros base por modelo')

    def _valor_campo(self, field, idx, cache):
        if field.default is not models.NOT_PROVIDED:
            return field.default() if callable(field.default) else field.default
        if getattr(field, 'auto_now', False) or getattr(field, 'auto_now_add', False):
            return timezone.now()
        if field.choices:
            return field.choices[idx % len(field.choices)][0]
        if isinstance(field, models.ForeignKey):
            rel = field.related_model
            objs = cache.get(rel)
            if objs:
                return objs[idx % len(objs)]
            existing = list(rel.objects.all()[:10])
            if existing:
                cache[rel] = existing
                return existing[idx % len(existing)]
            return None
        name = field.name.lower()
        if isinstance(field, (models.CharField, models.TextField)):
            if 'codigo' in name or 'numero' in name or 'serial' in name:
                return f'SIM-{field.model.__name__[:4].upper()}-{idx+1:03d}'
            if 'email' in name:
                return f'sim{idx+1}@bakely-demo.ec'
            if 'telefono' in name:
                return f'099000{idx+1:04d}'
            if 'placa' in name:
                return f'ABC-{1000+idx}'
            if 'estado' in name:
                return 'ACTIVO'
            if 'unidad' in name:
                return 'KG'
            if 'origen' in name:
                return 'SIM_IOT'
            return f'Simulado {field.name} #{idx+1}'
        if isinstance(field, models.IntegerField):
            return (idx + 1) * 10
        if isinstance(field, models.FloatField):
            return round(20.0 + idx * 1.5 + random.uniform(-0.5, 0.5), 2)
        if isinstance(field, models.DecimalField):
            return Decimal(str(round(10.0 + idx * 2.5, 2)))
        if isinstance(field, models.BooleanField):
            return bool(idx % 2 == 0)
        if isinstance(field, models.DateTimeField):
            return timezone.now()
        if isinstance(field, models.DateField):
            return timezone.localdate()
        return None

    @transaction.atomic
    def handle(self, *args, **options):
        n = options['cantidad']
        cache = {}
        orden_modelos = [
            'Equipo', 'RecetaInsumo', 'OrdenProduccion', 'Lote', 'UnidadSerializada',
            'RegistroEtapa', 'CorteDestilacion', 'Existencia', 'MovimientoKardex',
            'ConteoCiclico', 'Cliente', 'Vehiculo', 'Destino', 'Ruta', 'Pedido',
            'DetallePedido', 'Reserva', 'Despacho', 'DetalleDespacho', 'Venta',
            'Reclamo', 'CuentaContable', 'AsientoContable', 'LineaAsiento',
            'PresentacionLogistica', 'EmpaqueLogistico', 'LecturaIoT',
        ]
        creados_total = 0
        for nombre in orden_modelos:
            try:
                modelo = apps.get_model('core', nombre)
            except LookupError:
                continue
            creados = 0
            for i in range(n):
                kwargs = {}
                skip = False
                for f in modelo._meta.fields:
                    if f.primary_key or isinstance(f, models.AutoField):
                        continue
                    val = self._valor_campo(f, i, cache)
                    if val is None and not f.null and not f.blank:
                        skip = True
                        break
                    if val is not None:
                        kwargs[f.name] = val
                if skip:
                    continue
                lookup = {}
                for unique_field in ('codigo', 'numero', 'serial', 'placa'):
                    if unique_field in kwargs:
                        lookup[unique_field] = kwargs[unique_field]
                        break
                if lookup:
                    _, created = modelo.objects.get_or_create(defaults=kwargs, **lookup)
                else:
                    modelo.objects.create(**kwargs)
                    created = True
                if created:
                    creados += 1
            cache[modelo] = list(modelo.objects.all()[:20])
            creados_total += creados
            self.stdout.write(f'{nombre}: +{creados} creados (total en cache: {len(cache[modelo])})')
        self.stdout.write(self.style.SUCCESS(f'Listo. Total nuevos registros simulados: {creados_total}'))
