"""
BAKELY · Motores de informes (independientes del ORM: reciben dicts y devuelven bytes)

  pdf_ebr(datos)             Informe oficial de lote (eBR) con membrete UPEC
  pdf_manifiesto(contrato)   Manifiesto de carga y despacho (CEDI / clientes)
  pdf_kardex(datos)          Kardex y rendimiento WMS
  xlsx_auditoria(filas)      Bitácora de auditoría
  csv_auditoria(filas)       Bitácora en CSV (UTF-8 con BOM)
  xlsx_kardex(datos)         Kardex + rendimiento + existencias + IRA (fórmulas vivas)
  xlsx_analitica(paneles)    Indicadores de todos los módulos con su motivo cuando no hay dato
  xlsx_libro_diario(datos)   Libro diario + balance de comprobación + conciliación
"""
import csv
import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

AZUL = colors.HexColor("#0F172A")
VERDE_UPEC = colors.HexColor("#0E7C4A")
GRIS = colors.HexColor("#64748B")
GRIS_CLARO = colors.HexColor("#F1F5F9")

_ss = getSampleStyleSheet()
ST = {
    "h1": ParagraphStyle("h1", parent=_ss["Heading1"], fontSize=15, textColor=AZUL, spaceAfter=2, leading=18),
    "h2": ParagraphStyle("h2", parent=_ss["Heading2"], fontSize=11, textColor=VERDE_UPEC, spaceBefore=10, spaceAfter=4),
    "p": ParagraphStyle("p", parent=_ss["Normal"], fontSize=8.5, leading=11),
    "small": ParagraphStyle("s", parent=_ss["Normal"], fontSize=7, leading=9, textColor=GRIS),
    "cell": ParagraphStyle("c", parent=_ss["Normal"], fontSize=7.5, leading=9),
    "center": ParagraphStyle("ce", parent=_ss["Normal"], fontSize=8, alignment=TA_CENTER),
    "th": ParagraphStyle("th", parent=_ss["Normal"], fontSize=7.5, leading=9, textColor=colors.white,
                         fontName="Helvetica-Bold"),
}


def _qr(texto, size=22 * mm):
    w = QrCodeWidget(texto)
    b = w.getBounds()
    d = Drawing(size, size, transform=[size / (b[2] - b[0]), 0, 0, size / (b[3] - b[1]), 0, 0])
    d.add(w)
    return d


def _membrete(titulo, subtitulo, institucion, planta):
    def dibujar(canvas, doc):
        canvas.saveState()
        w, h = doc.pagesize
        canvas.setFillColor(AZUL)
        canvas.rect(0, h - 22 * mm, w, 22 * mm, fill=1, stroke=0)
        canvas.setFillColor(VERDE_UPEC)
        canvas.rect(0, h - 23.5 * mm, w, 1.5 * mm, fill=1, stroke=0)
        canvas.setStrokeColor(colors.white)
        canvas.circle(18 * mm, h - 11 * mm, 7.5 * mm, fill=1, stroke=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawCentredString(18 * mm, h - 12.2 * mm, "UPEC")
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawString(29 * mm, h - 9.5 * mm, institucion.upper())
        canvas.setFont("Helvetica", 8.5)
        canvas.drawString(29 * mm, h - 14.5 * mm, f"{planta} · Sistema BAKELY ERP")
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawRightString(w - 12 * mm, h - 9.5 * mm, titulo)
        canvas.setFont("Helvetica", 7.5)
        canvas.drawRightString(w - 12 * mm, h - 14.5 * mm, subtitulo)
        canvas.setFillColor(GRIS)
        canvas.setFont("Helvetica", 6.5)
        canvas.drawString(12 * mm, 8 * mm, f"Documento generado por BAKELY · {datetime.now():%Y-%m-%d %H:%M} · "
                                           "Las firmas electrónicas se registran en la bitácora de auditoría.")
        canvas.drawRightString(w - 12 * mm, 8 * mm, f"Página {doc.page}")
        canvas.restoreState()
    return dibujar


def _tabla(data, col_widths=None, header=True, zebra=True):
    filas = [[c if hasattr(c, "wrap") else Paragraph(str(c if c is not None else "—"), ST["cell"]) for c in fila]
             for fila in data]
    if header:
        filas[0] = [Paragraph(str(h), ST["th"]) for h in data[0]]
    t = Table(filas, colWidths=col_widths, repeatRows=1 if header else 0)
    estilo = [("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#CBD5E1")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    if header:
        estilo.append(("BACKGROUND", (0, 0), (-1, 0), AZUL))
    if zebra:
        estilo += [("BACKGROUND", (0, r), (-1, r), GRIS_CLARO) for r in range(1 if header else 0, len(data)) if r % 2 == 0]
    t.setStyle(TableStyle(estilo))
    return t


def _kv(pares, col=2):
    filas, fila = [], []
    for k, v in pares:
        fila += [Paragraph(f"<font color='#64748B'>{k}</font>", ST["cell"]),
                 Paragraph(f"<b>{v if v not in (None, '') else '—'}</b>", ST["cell"])]
        if len(fila) == col * 2:
            filas.append(fila)
            fila = []
    if fila:
        filas.append(fila + [""] * (col * 2 - len(fila)))
    t = Table(filas)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E2E8F0")),
                           ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return t


def _sello(conforme):
    if conforme is True:
        return "<font color='#0E7C4A'><b>CONFORME</b></font>"
    if conforme is False:
        return "<font color='#B91C1C'><b>NO CONFORME</b></font>"
    return "<font color='#D97706'><b>PENDIENTE</b></font>"


def _firmas(firmantes):
    celdas = [Paragraph(f"<br/><br/>______________________________<br/><b>{f.get('nombre') or '(sin firmar)'}</b><br/>"
                        f"<font color='#64748B'>{f['cargo']}</font><br/><font size='6' color='#64748B'>"
                        f"{f.get('fecha') or ''}</font>", ST["center"]) for f in firmantes]
    t = Table([celdas])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return KeepTogether([Spacer(1, 6 * mm), t])


def _doc(buf, titulo, subtitulo, meta, pagesize=A4):
    doc = SimpleDocTemplate(buf, pagesize=pagesize, topMargin=30 * mm, bottomMargin=16 * mm, leftMargin=12 * mm,
                            rightMargin=12 * mm, title=titulo, author="BAKELY · UPEC")
    return doc, _membrete(titulo, subtitulo, meta.get("institucion", "Universidad Politécnica Estatal del Carchi"),
                          meta.get("planta", "Planta de Almidones y Licores"))


# =============================================================================
def pdf_ebr(d: dict) -> bytes:
    buf = io.BytesIO()
    lote = d["lote"]
    doc, cb = _doc(buf, "INFORME OFICIAL DE LOTE · eBR", f"Lote {lote['codigo']}", d.get("meta", {}))
    el = []
    cab = Table([[[Paragraph(lote["producto"], ST["h1"]),
                   Paragraph(f"SKU {lote['sku']} · {lote['linea']} · Estado: <b>{lote['estado']}</b>", ST["p"]),
                   Paragraph(f"Resultado de controles: {_sello(d.get('conforme_global'))}", ST["p"])],
                  _qr(d.get("meta", {}).get("url_trazabilidad") or lote["codigo"])]], colWidths=[150 * mm, 36 * mm])
    cab.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    el.append(cab)
    el.append(Paragraph("1. Identificación del lote", ST["h2"]))
    el.append(_kv([("Código de lote", lote["codigo"]), ("Cantidad", f"{lote['cantidad']} {lote['unidad']}"),
                   ("Fecha de elaboración", lote["elaboracion"]), ("Fecha de caducidad", lote.get("caducidad")),
                   ("Orden de producción", d.get("orden", {}).get("codigo")),
                   ("Equipo principal", d.get("orden", {}).get("equipo")),
                   ("Graduación final (% ABV)", lote.get("abv")), ("Humedad final (%)", lote.get("humedad")),
                   ("Cenizas (%)", lote.get("cenizas")), ("Certificado de inocuidad", lote.get("certificado")),
                   ("Costo unitario", lote.get("costo")), ("Cajas ITF-14", lote.get("cajas"))]))
    if d.get("origenes"):
        el.append(Paragraph("2. Genealogía · materias primas de origen", ST["h2"]))
        el.append(_tabla([["Lote MP", "Materia prima", "Proveedor", "Procedencia", "Cantidad"]] +
                         [[o["lote"], o["producto"], o.get("proveedor"), o.get("procedencia"), o.get("cantidad")]
                          for o in d["origenes"]], col_widths=[30 * mm, 48 * mm, 40 * mm, 38 * mm, 30 * mm]))
    el.append(Paragraph("3. Registro de etapas y puntos de control", ST["h2"]))
    filas = [["Fecha", "Estación / Etapa", "Control", "Variables", "Resultado", "Operario / Aprobó"]]
    for r in d.get("registros", []):
        vars_ = "<br/>".join(f"{k}: <b>{v}</b>" for k, v in (r.get("variables") or {}).items()) or "—"
        res = _sello(r["conforme"]) + ("<br/><font size='6' color='#B91C1C'>" + "; ".join(r["desviaciones"]) + "</font>"
                                       if r.get("desviaciones") else "")
        filas.append([r["fecha"], f"<b>{r['etapa']}</b><br/><font color='#64748B'>{r['estacion']}</font>", r["control"],
                      vars_, res, f"{r['registrado_por']}<br/><font color='#64748B'>{r.get('aprobado_por') or ''}</font>"])
    el.append(_tabla(filas, col_widths=[24 * mm, 38 * mm, 16 * mm, 46 * mm, 34 * mm, 28 * mm]))
    if d.get("cortes"):
        el.append(Paragraph("4. PCC-1 · Cortes de destilación", ST["h2"]))
        filas = [["Alambique", "Carga (L @ %ABV)", "Cabezas (L)", "Corazón (L @ %ABV)", "Colas (L)",
                  "Metanol mg/100 mL a.a.", "Resultado"]]
        for c in d["cortes"]:
            filas.append([c["alambique"], f"{c['carga_l']} @ {c['abv_carga']}", c["cabezas_l"],
                          f"<b>{c['corazon_l']} @ {c['abv_corazon']}</b>", c["colas_l"], c.get("metanol"),
                          _sello(c["conforme"]) + (f"<br/><font size='6'>{'; '.join(c.get('motivos') or [])}</font>"
                                                   if c.get("motivos") else "")])
        el.append(_tabla(filas, col_widths=[22 * mm, 28 * mm, 20 * mm, 30 * mm, 18 * mm, 28 * mm, 40 * mm]))
    if d.get("iot_resumen"):
        el.append(Paragraph("5. Lecturas de proceso (resumen)", ST["h2"]))
        el.append(_tabla([["Equipo", "Variable", "Origen", "Mín", "Máx", "Promedio", "Lecturas", "Fuera de rango"]] +
                         [[i["equipo"], i["variable"], i.get("origen", ""), i["min"], i["max"], i["promedio"], i["n"],
                           i["alertas"]] for i in d["iot_resumen"]]))
        el.append(Paragraph("Origen SIMULADO = datos de demostración; MANUAL = tomado por un operario; "
                            "DISPOSITIVO = recibido por API/MQTT.", ST["small"]))
    if d.get("balance"):
        el.append(Paragraph("6. Balance de materia", ST["h2"]))
        etq = {"entrada": "Entrada (consumo MP)", "salida": "Salida (producto)", "merma": "Mermas registradas",
               "no_contabilizado": "No contabilizado", "rendimiento_pct": "Rendimiento (%)", "merma_pct": "Merma (%)",
               "lap_carga": "LAP cargado (L)", "lap_corazon": "LAP en corazón (L)", "lap_fracciones": "LAP fracciones (L)",
               "recuperacion_corazon_pct": "Recuperación en corazón (%)", "perdida_lap_pct": "Pérdida de alcohol (%)",
               "motivo": "Observación"}
        el.append(_kv([(etq.get(k, k), v) for k, v in d["balance"].items() if v is not None and k in etq]))
        el.append(Paragraph("LAP = litros de alcohol puro = volumen × %ABV / 100.", ST["small"]))
    el.append(Paragraph("7. Liberación y firmas de aprobación", ST["h2"]))
    el.append(_kv([("Liberado por", lote.get("liberado_por")), ("Fecha de liberación", lote.get("fecha_liberacion"))]))
    el.append(_firmas(d.get("firmas") or [{"cargo": "Operario responsable"}, {"cargo": "Control de Calidad"},
                                           {"cargo": "Director de Planta UPEC"}]))
    doc.build(el, onFirstPage=cb, onLaterPages=cb)
    return buf.getvalue()


def pdf_manifiesto(contrato: dict, meta: dict = None) -> bytes:
    buf = io.BytesIO()
    desp = contrato["despacho"]
    doc, cb = _doc(buf, "MANIFIESTO DE CARGA", f"Despacho {desp['codigo']}", meta or {})
    destino = contrato["destino"]
    el = [Paragraph(f"Despacho {desp['codigo']} hacia {destino.get('nombre') or destino.get('cedi_codigo')}", ST["h1"]),
          Paragraph(f"Contrato <b>{contrato['tipo_mensaje']}</b> v{contrato['version_contrato']} · emitido "
                    f"{contrato['emitido_en'][:19].replace('T', ' ')}", ST["p"])]
    t = desp.get("transporte", {})
    el.append(Paragraph("Datos de transporte", ST["h2"]))
    el.append(_kv([("Fecha programada", desp["fecha_programada"][:16].replace("T", " ")),
                   ("Guía de remisión", desp.get("guia_remision")), ("Transportista", t.get("transportista")),
                   ("Placa", t.get("placa")), ("Conductor", t.get("conductor")),
                   ("Pedidos", ", ".join(desp.get("pedidos") or []) or "Traslado sin pedido")]))
    el.append(Paragraph("Detalle de carga", ST["h2"]))
    filas = [["SKU / Descripción", "Lote", "Cant.", "Emp.", "Cajas ITF-14", "Elab. / Cad.", "Calidad"]]
    for i in contrato["items"]:
        c = i["calidad"]
        cal = (f"{c.get('graduacion_alcoholica_abv')}% ABV · PCC-1 {'OK' if c.get('pcc1_conforme') else 'NO'}"
               if i["linea"] == "BEBIDA" else f"Humedad {c.get('humedad_pct')}%")
        cajas = "<br/>".join(f"{x['codigo']} ({x['itf14']})" for x in i.get("cajas", [])) or "—"
        filas.append([f"<b>{i['sku']}</b><br/>{i['descripcion']}", i["lote"], f"{i['cantidad']} {i['unidad']}",
                      i["unidades_empaque"], cajas, f"{i['fecha_elaboracion']}<br/>{i.get('fecha_caducidad') or '—'}", cal])
    el.append(_tabla(filas, col_widths=[42 * mm, 24 * mm, 20 * mm, 10 * mm, 38 * mm, 20 * mm, 32 * mm]))
    tot = contrato["totales"]
    el.append(Spacer(1, 3 * mm))
    el.append(_kv([("Líneas", tot["lineas"]), ("Kg de almidón", tot["kg_almidon"]), ("Botellas", tot["botellas"]),
                   ("Cajas", tot.get("cajas", 0))], col=4))
    el.append(_firmas([{"cargo": "Despachó (Almacén Planta)"}, {"cargo": "Transportista"}, {"cargo": "Recibió"}]))
    doc.build(el, onFirstPage=cb, onLaterPages=cb)
    return buf.getvalue()


def pdf_kardex(d: dict) -> bytes:
    buf = io.BytesIO()
    doc, cb = _doc(buf, "KARDEX Y RENDIMIENTO", d.get("periodo", ""), d.get("meta", {}), pagesize=landscape(A4))
    ira = d.get("ira")
    el = [Paragraph("Kardex valorado por lote y rendimiento de planta", ST["h1"]),
          _kv([("Periodo", d.get("periodo")), ("Movimientos", len(d.get("movimientos", []))),
               ("Exactitud de inventario (IRA)", f"{ira} %" if ira is not None else "Sin conteos"),
               ("Meta IRA", ">= 95 %")], col=4)]
    if d.get("rendimiento"):
        el.append(Paragraph("Rendimiento por orden", ST["h2"]))
        el.append(_tabla([["Orden", "Producto", "Entrada", "Salida", "Merma", "Rendimiento %", "Recup. alcohol %"]] +
                         [[r["orden"], r["producto"], r["entrada"], r["salida"], r["merma"], r.get("rendimiento_pct"),
                           r.get("recuperacion_corazon_pct")] for r in d["rendimiento"]]))
    if d.get("mermas"):
        el.append(Paragraph("Mermas por motivo", ST["h2"]))
        el.append(_tabla([["Motivo", "Cantidad", "Unidad"]] + [[m["motivo"], m["cantidad"], m["unidad"]] for m in d["mermas"]]))
    el.append(PageBreak())
    el.append(Paragraph("Movimientos", ST["h2"]))
    el.append(_tabla([["Fecha", "Tipo", "SKU", "Lote", "Cantidad", "Costo u.", "Origen", "Destino", "Saldo", "Usuario", "Ref."]] +
                     [[m["fecha"], m["tipo"], m["sku"], m["lote"], f"{m['signo']}{m['cantidad']} {m['unidad']}",
                       m.get("costo"), m.get("origen"), m.get("destino"), m["saldo"], m["usuario"], m.get("referencia")]
                      for m in d.get("movimientos", [])]))
    doc.build(el, onFirstPage=cb, onLaterPages=cb)
    return buf.getvalue()


# =============================================================================
_H_FILL = PatternFill("solid", fgColor="0F172A")
_H_FONT = Font(bold=True, color="FFFFFF")


def _hoja(ws, titulo, encabezados, filas, anchos=None):
    ws.title = titulo[:31]
    ws.append(encabezados)
    for c in ws[1]:
        c.fill, c.font = _H_FILL, _H_FONT
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for f in filas:
        ws.append([float(x) if hasattr(x, "as_tuple") else x for x in f])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(encabezados, 1):
        ancho = (anchos or {}).get(h)
        if not ancho:
            muestra = [len(str(h))] + [len(str(f[i - 1])) for f in filas[:200] if i - 1 < len(f)]
            ancho = min(max(muestra) + 2, 60)
        ws.column_dimensions[get_column_letter(i)].width = ancho
    return ws


def _guardar(wb):
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


CAMPOS_AUDITORIA = ["Fecha/hora", "Usuario", "Rol", "Estación usuario", "Módulo", "Acción", "Entidad", "ID", "Objeto",
                    "Estación del dato", "Cambios (antes → después)", "Sobrescritura admin", "IP", "Detalle"]


def _fila_auditoria(r):
    cambios = "; ".join(f"{k}: {v[0]} → {v[1]}" for k, v in (r.get("cambios") or {}).items())
    return [r["timestamp"], r["username"], r.get("rol"), r.get("estacion_usuario"), r.get("modulo"), r["accion"],
            r.get("modelo"), r.get("objeto_id"), r.get("objeto_repr"), r.get("estacion_objeto"), cambios,
            "SÍ" if r.get("sobrescritura_admin") else "", r.get("ip"), r.get("detalle")]


def xlsx_auditoria(filas: list) -> bytes:
    wb = Workbook()
    ws = _hoja(wb.active, "Bitácora", CAMPOS_AUDITORIA, [_fila_auditoria(r) for r in filas],
               anchos={"Cambios (antes → después)": 60, "Objeto": 34, "Detalle": 40})
    n = len(filas) + 1
    ws.conditional_formatting.add(f"A2:N{n}", FormulaRule(formula=['$L2="SÍ"'], fill=PatternFill("solid", fgColor="FEF3C7"),
                                                          font=Font(bold=True, color="92400E")))
    ws.conditional_formatting.add(f"A2:N{n}", FormulaRule(formula=['$F2="DENEGADO"'],
                                                          fill=PatternFill("solid", fgColor="FEE2E2")))
    rs = wb.create_sheet("Resumen")
    rs.append(["Indicador", "Valor"])
    for c in rs[1]:
        c.fill, c.font = _H_FILL, _H_FONT
    rs.append(["Eventos totales", f"=COUNTA(Bitácora!A2:A{n})"])
    rs.append(["Sobrescrituras administrativas", f'=COUNTIF(Bitácora!L2:L{n},"SÍ")'])
    rs.append(["Intentos denegados", f'=COUNTIF(Bitácora!F2:F{n},"DENEGADO")'])
    rs.append(["Inicios de sesión fallidos", f'=COUNTIF(Bitácora!F2:F{n},"LOGIN_KO")'])
    rs.append(["Acciones por asistente", f'=COUNTIF(Bitácora!F2:F{n},"ASISTENTE")'])
    rs.column_dimensions["A"].width, rs.column_dimensions["B"].width = 34, 14
    return _guardar(wb)


def csv_auditoria(filas: list) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(CAMPOS_AUDITORIA)
    for r in filas:
        w.writerow(_fila_auditoria(r))
    return ("﻿" + out.getvalue()).encode("utf-8")


def xlsx_kardex(d: dict) -> bytes:
    wb = Workbook()
    movs = d.get("movimientos", [])
    _hoja(wb.active, "Kardex",
          ["Fecha", "Tipo", "SKU", "Producto", "Lote", "Entrada", "Salida", "Unidad", "Costo unitario", "Valor", "Origen",
           "Destino", "Saldo lote", "Documento", "Usuario", "Estación"],
          [[m["fecha"], m["tipo"], m["sku"], m.get("producto"), m["lote"],
            m["cantidad"] if m["signo"] == "+" else None, m["cantidad"] if m["signo"] == "-" else None, m["unidad"],
            m.get("costo"), None, m.get("origen"), m.get("destino"), m["saldo"], m.get("referencia"), m["usuario"],
            m.get("estacion")] for m in movs])
    ws = wb["Kardex"]
    for i in range(2, len(movs) + 2):
        ws[f"J{i}"] = f'=IF(I{i}="","",ROUND(I{i}*(N(F{i})+N(G{i})),2))'
    n = len(movs) + 1
    ws.append([])
    ws.append(["TOTALES", "", "", "", "", f"=SUM(F2:F{n})", f"=SUM(G2:G{n})", "", "", f"=SUM(J2:J{n})"])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    _hoja(wb.create_sheet(), "Rendimiento",
          ["Orden", "Producto", "Línea", "Entrada", "Salida", "Merma", "Rendimiento %", "LAP carga", "LAP corazón",
           "Recuperación alcohol %", "Observación"],
          [[r["orden"], r["producto"], r.get("linea"), r["entrada"], r["salida"], r["merma"], None, r.get("lap_carga"),
            r.get("lap_corazon"), None, r.get("motivo") or ""] for r in d.get("rendimiento", [])])
    rw = wb["Rendimiento"]
    for i in range(2, rw.max_row + 1):
        rw[f"G{i}"] = f'=IF(AND(D{i}>0,K{i}=""),ROUND(E{i}/D{i}*100,2),"")'
        rw[f"J{i}"] = f'=IF(N(H{i})>0,ROUND(I{i}/H{i}*100,2),"")'
    _hoja(wb.create_sheet(), "Existencias",
          ["Zona", "Ubicación", "SKU", "Lote", "Cantidad", "Unidad", "Costo unitario", "Valor", "Caducidad",
           "Días para caducar", "Estado"],
          [[e["zona"], e["ubicacion"], e["sku"], e["lote"], e["cantidad"], e["unidad"], e.get("costo"), None,
            e.get("caducidad"), e.get("dias"), e.get("estado")] for e in d.get("existencias", [])])
    ex = wb["Existencias"]
    for i in range(2, ex.max_row + 1):
        ex[f"H{i}"] = f'=IF(G{i}="","",ROUND(E{i}*G{i},2))'
    conteos = d.get("conteos", [])
    _hoja(wb.create_sheet(), "IRA", ["Fecha", "Ubicación", "Lote", "Sistema", "Físico", "Diferencia", "Dif. %", "Exacto (±2%)"],
          [[c["fecha"], c["ubicacion"], c["lote"], c["sistema"], c["fisico"], None, None, None] for c in conteos])
    iw = wb["IRA"]
    for i in range(2, iw.max_row + 1):
        iw[f"F{i}"] = f"=E{i}-D{i}"
        iw[f"G{i}"] = f'=IF(D{i}=0,IF(E{i}=0,0,100),ROUND(ABS(F{i})/D{i}*100,2))'
        iw[f"H{i}"] = f'=IF(G{i}<=2,"SÍ","NO")'
    m = iw.max_row
    iw.append([])
    iw.append(["IRA %", "", "", "", "", "", "", f'=IF(COUNTA(H2:H{m})=0,"",ROUND(COUNTIF(H2:H{m},"SÍ")/COUNTA(H2:H{m})*100,2))'])
    iw[f"A{iw.max_row}"].font = Font(bold=True)
    return _guardar(wb)


def xlsx_analitica(paneles: list, periodo: str) -> bytes:
    """paneles: [{"nombre", "indicadores": [...], "tablas": {nombre: (encabezados, filas)}}]"""
    wb = Workbook()
    resumen = wb.active
    filas = []
    for p in paneles:
        for i in p["indicadores"]:
            filas.append([p["nombre"], i["nombre"], i["valor"] if i["disponible"] else None, i["unidad"],
                          i.get("base"), "" if i["disponible"] else i["motivo"]])
    _hoja(resumen, "Indicadores", ["Módulo", "Indicador", "Valor", "Unidad", "Registros base", "Sin dato porque…"], filas,
          anchos={"Sin dato porque…": 60, "Indicador": 44})
    resumen.append([])
    resumen.append([f"Periodo: {periodo}. Indicadores calculados solo con datos registrados en BAKELY."])
    for p in paneles:
        for nombre, (enc, fs) in p.get("tablas", {}).items():
            _hoja(wb.create_sheet(), nombre, enc, fs)
    return _guardar(wb)


def xlsx_libro_diario(d: dict) -> bytes:
    wb = Workbook()
    _hoja(wb.active, "Libro diario", ["Asiento", "Fecha", "Origen", "Descripción", "Cuenta", "Nombre", "Debe", "Haber",
                                      "Detalle"], d["lineas"], anchos={"Descripción": 50, "Nombre": 36, "Detalle": 40})
    ws = wb.active
    n = len(d["lineas"]) + 1
    ws.append([])
    ws.append(["TOTALES", "", "", "", "", "", f"=SUM(G2:G{n})", f"=SUM(H2:H{n})"])
    ws.append(["Cuadra", "", "", "", "", "", f'=IF(ROUND(G{n + 2}-H{n + 2},2)=0,"SÍ","NO")'])
    _hoja(wb.create_sheet(), "Balance", ["Cuenta", "Nombre", "Tipo", "Debe", "Haber", "Saldo deudor", "Saldo acreedor"],
          d["balance"])
    _hoja(wb.create_sheet(), "Conciliación", ["Cuenta", "Nombre", "Saldo contable", "Valor inventario", "Diferencia",
                                              "Concilia"], d["conciliacion"])
    return _guardar(wb)
