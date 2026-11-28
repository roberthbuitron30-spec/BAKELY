# BAKELY ERP · Planta de Almidones y Licores UPEC

Versión 2: BAKELY pasa de WMS/MES de planta a un ERP modular. Tiene siete módulos más un componente transversal de trazabilidad, y cada módulo tiene un asistente escrito y por voz. Este documento describe lo que hay en el código y separa lo que está probado de lo que aún no.

---

## 1. Auditoría de partida (v1) y estado en v2

| Área | v1 (auditado) | v2 |
|---|---|---|
| Producción, eBR, PC/PCC-1 | Implementado y probado | Se conserva. Se agregan plan vs. ejecutado, costo por lote, balance de materia y capacidad |
| Kardex, FEFO/FIFO, IRA | Implementado y probado | Cada movimiento exige su documento de origen. Se agregan reservas, costo y asiento contable |
| Auditoría | Implementada | Bitácora de solo inserción **verificada por pruebas**. Los intentos denegados se conservan aunque el servicio se revierta |
| QR | Solo token por lote | QR por lote, unidad y caja, con resolución unificada |
| ITF-14 | No existía | GTIN-13/14 con dígito GS1 y símbolo ITF-14 (I2of5). La decodificación del símbolo está probada |
| Proveedores, OC, clientes, ventas, contabilidad, vehículos, rutas | No existían | Implementados (ver §2) |
| Sensores IoT | Probados solo con datos simulados | **Sigue igual.** El endpoint HTTP, el puente MQTT y el simulador están probados. **Ningún sensor físico está verificado** (`Equipo.sensor_verificado = False`). Cada lectura indica su origen: DISPOSITIVO, MANUAL o SIMULADO |
| Envío al CEDI y Odoo | Nunca probados contra servidores reales | El contrato JSON v2.0.0 y la confirmación del CEDI están probados localmente. **El envío real no está probado.** El conector Odoo de v1 **no se portó** |
| GPS y optimización de rutas | No existían | **No implementados.** Las paradas se ordenan por reglas (prioridad → ciudad → fecha requerida). Distancia y costo se registran a mano o con el odómetro |

## 2. Mapa de módulos

| # | Módulo | Qué hace | Rutas web / API |
|---|---|---|---|
| 1 | Abastecimiento | Proveedores internos UPEC y externos. Necesidades por receta y por mínimos/punto de reorden. OC en borrador → aprobada → recepción con inspección PC-1 (cuarentena automática). Lead time, cumplimiento y rechazo | `/planta/abastecimiento/` · `/api/abastecimiento/…` |
| 2 | Producción / PCC | Órdenes con lote único, consumos y producción por Kardex, etapas firmadas, PCC-1 de destilación, liberación con criterio, lecturas manuales, rendimiento y merma | `/planta/ordenes/` · `/api/produccion/…` |
| 3 | Inventarios | Kardex con documento de origen, mapa WMS, conteos con ajuste autorizado, alertas, punto de reorden (solo con historia suficiente) y valorización | `/planta/inventarios/` · `/api/inventarios/…` |
| 4 | Distribución | Despachos desde pedidos reservados o traslados al CEDI. Picking, escaneo ITF-14, confirmación, entrega con costo y km, rutas por reglas, contrato CEDI | `/planta/distribucion/` · `/api/distribucion/…` |
| 5 | Clientes / ventas | Clientes por tipo y canal, pedidos web y comerciales, reserva FEFO (todo o nada), factura con IVA por producto, reclamos y devoluciones con nota de crédito | `/planta/ventas/` · `/api/ventas/…` |
| 6 | Talento humano | Usuarios, roles, matriz por módulo (0 ninguno … 4 autorizar), excepciones por usuario, estación, bitácora y sesiones | `/planta/usuarios/` · `/api/talento/…` |
| 7 | Contabilidad | Asientos automáticos de partida doble, libro diario y mayor, balance de comprobación, estado de resultados, conciliación inventario ↔ contabilidad | `/planta/contabilidad/` · `/api/contabilidad/…` |
| T | Trazabilidad y red | Resolución de QR, ITF-14, GTIN, serie, caja, lote o documento. Trazabilidad atrás (proveedor → OC → recepción → orden → PCC) y adelante (Kardex → cajas → despachos → pedidos → clientes → reclamos). Red proveedores → planta → CEDI/clientes | `/planta/trazabilidad/` · `/api/codigos/` · `/trazabilidad/<qr>/` |

**Analítica** (`/planta/analitica/`, `/api/analitica/<modulo>/`): cada indicador se calcula con registros reales. Si no hay base suficiente, devuelve `disponible: false` con el `motivo` y la pantalla muestra «Sin dato» en lugar de una cifra.

**Asistentes** (botón «Asistente» en cada pantalla, `/api/asistente/<modulo>/`): hay uno por módulo y uno para clientes en la tienda. Cada uno puede:
- **Registrar.** Propone la acción, valida el rango físico y la estación, espera «sí» o «no» y luego ejecuta el mismo servicio que la pantalla, con auditoría `ASISTENTE`.
- **Filtrar** por estado, fecha, proveedor, cliente, etc.
- **Buscar lotes** por código, QR o ITF-14.
- **Buscar registros.**
- **Mostrar indicadores.**

La voz usa el reconocimiento de voz del navegador (es-EC; requiere HTTPS o localhost) y `speechSynthesis` con controles para activar, silenciar y detener. Texto y voz comparten el mismo historial guardado en la base. Contabilidad y Talento son de solo lectura.

## 3. Arquitectura

```
bakely/                settings (MySQL; SQLite con DB_ENGINE=sqlite), urls
core/models.py         modelos con CheckConstraints, UniqueConstraints e índices
core/migrations/       0001 (v1, intacta) · 0002_erp_modular (conserva pedidos v1: cliente → usuario_web)
core/permissions.py    matriz rol × módulo × nivel, regla de estación, decoradores y permisos DRF
core/services/         ÚNICA vía de escritura (pantallas, API y asistentes llaman aquí)
  auditoria · inventario · abastecimiento · produccion · ventas · distribucion
  trazabilidad · contabilidad · analitica · etiquetas · iot
core/chat/             nlu.py (español, números dictados) · bots.py (8 asistentes)
core/views/            pantallas por módulo · exports.py · reportes_render.py (PDF/Excel/CSV)
core/api_views.py      API REST (DRF) · api_urls.py
core/management/commands/  seed_bakely · simular_iot · mqtt_bridge
core/tests/            106 pruebas
templates/ static/     interfaz «Industrial Glassmorphism» y asistente (static/js/asistente.js)
iot/                   plantilla ESP32 y flujo Node-RED (no probados con hardware)
```

## 4. Comandos

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # ajuste base de datos, claves y prefijo GS1

# Base de datos
python manage.py migrate
# Maestros (productos, recetas, ubicaciones, equipos, usuarios por rol, proveedores, clientes, plan de cuentas)
python manage.py seed_bakely
# Opcional: 4 meses de operación de ejemplo generada por los servicios (todo cuadra y concilia)
python manage.py seed_bakely --demo

python manage.py runserver      # http://localhost:8000  ·  planta en /planta/

# Pruebas (106). Rápido con SQLite:
DB_ENGINE=sqlite python manage.py test core

# IoT
python manage.py simular_iot --rondas 10 --intervalo 5 --fuera 0.1   # origen SIMULADO
python manage.py mqtt_bridge                                        # origen DISPOSITIVO (requiere paho-mqtt y broker)
```

Usuarios de la demo (clave `Bakely2026!`, cámbiela):
- `director` (admin)
- `compras`
- `comercial`
- `logistica`
- `contador`
- `op.recepcion`, `op.almidones`, `op.fermentacion`, `op.destilacion`, `op.envasado`, `op.almacen`
- `cliente.demo`

## 5. Qué cubren las pruebas

| Archivo | Cobertura |
|---|---|
| `test_permisos.py` | Matriz por rol, excepciones por usuario, usuario desactivado → lectura, regla de estación, 403 por pantalla, POST sin nivel auditado, bitácora inmutable, login y login fallido |
| `test_modulos.py` | OC (borrador, aprobación, PC-1, cuarentena, necesidades), producción (rendimiento, costo, liberación, PCC-1, estación), Kardex (documento de origen, stock negativo, merma, conteo → ajuste autorizado, FEFO), ventas y distribución (reserva todo-o-nada, ciclo completo con IVA, mayoría de edad, devolución, ruta y odómetro) |
| `test_trazabilidad.py` | Dígito GS1, GTIN-13/14, ITF inválido, **decodificación del símbolo ITF-14**, SVG, cajas y series, resolución de cada tipo de código, atrás y adelante, red, página pública sin costos, PDF de etiquetas |
| `test_contabilidad_analitica.py` | Asiento descuadrado o en cuenta de grupo rechazado, asiento de compra, todos los asientos de la demo cuadran, balance y conciliación, estado de resultados contra facturas, mayor = saldo; KPIs «sin dato» con motivo y KPIs calculados con datos |
| `test_api.py` | Token, permisos por módulo, compra completa por API, errores de negocio → 400, lote/trazabilidad/códigos, lectura manual y denegación auditada, analítica, reportes, IoT con clave de dispositivo, contrato y confirmación CEDI, catálogo sin costos |
| `test_chat.py` | NLU (intenciones, números dictados, códigos, rangos), registro con confirmación, cancelación, valor imposible, estación ajena, conteo, filtros y búsquedas, ITF-14, KPIs, bot de solo lectura, sin acceso, historial voz/texto, frase para voz, bot de cliente (catálogo, trazabilidad, pedido solo con correo), endpoints HTTP |
| `test_integracion.py` | Todas las pantallas con 9 perfiles (ninguna falla), candados, acciones por formulario, exportaciones PDF/Excel/CSV/JSON, simulador IoT, puente MQTT, **migración v1 → v2 sin pérdida de datos** |

## 6. Pendiente o extensible (no declarado como implementado)

- **Sensores físicos.** Hay que conectar y calibrar cada uno contra un instrumento y recién entonces marcar `sensor_verificado`. El firmware de `iot/` es una plantilla sin probar.
- **GPS y optimización de rutas.** No existen; hoy se usan orden por reglas y odómetro.
- **CEDI y Odoo.** Falta probar el envío contra el servidor real del CEDI. El conector Odoo de v1 no se portó.
- **GS1.** `GS1_PREFIJO_EMPRESA=7860000` es un **marcador**: hay que reemplazarlo por el prefijo asignado por GS1 Ecuador antes de imprimir etiquetas comerciales. GS1-128 con lote (IA 10) en la caja queda como extensión.
- **Normativa.** Hay que validar los límites de PC-1/PCC-1 (metanol) con la norma INEN vigente y las tarifas de IVA e ICE con el SRI. El plan de cuentas es simplificado y de uso interno; no es facturación electrónica.
- **Contenido de la tienda.** Las fotos de productos y el sello UPEC definitivos son marcadores.
- **Interfaz.** Fuentes, Bootstrap (grid y utilidades), Lucide y Chart.js se cargan por CDN. Sin conexión, la interfaz funciona pero pierde iconos y gráficos.
