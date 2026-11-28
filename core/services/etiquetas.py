"""
Generación de códigos QR e ITF-14 (SVG para pantalla, PDF para imprimir etiquetas).

ITF-14: Interleaved 2 of 5 de 14 dígitos (el dígito de control ya viene en el GTIN-14), con barras
portadoras (bearer bars) y zonas de silencio. Verifique la calidad de impresión con un lector real
antes de usarlo con clientes o el CEDI: la impresora y el material de la etiqueta influyen.
"""
import io

from reportlab.graphics import renderSVG
from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing, Rect
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas


def _qr_drawing(texto, size):
    w = QrCodeWidget(texto, barLevel="M")
    b = w.getBounds()
    d = Drawing(size, size, transform=[size / (b[2] - b[0]), 0, 0, size / (b[3] - b[1]), 0, 0])
    d.add(w)
    return d


def _limpiar_svg(svg):
    """Quita el prólogo XML y hace únicos los id internos: reportlab usa siempre id="clip", y con varios
    SVG en la misma página el recorte de uno (p. ej. el QR de 120 px) se aplicaba a los demás."""
    import uuid
    i = svg.find("<svg")
    svg = svg[i:] if i >= 0 else svg
    sufijo = uuid.uuid4().hex[:8]
    return svg.replace('id="clip"', f'id="clip-{sufijo}"').replace("url(#clip)", f"url(#clip-{sufijo})")


def qr_svg(texto, size=120):
    return _limpiar_svg(renderSVG.drawToString(_qr_drawing(texto, size)))


def _itf14_drawing(codigo, ancho_pt):
    """
    Símbolo ITF-14: barras I2of5 + zona de silencio de 10 módulos a cada lado + marco portador
    (bearer bar) alrededor, sin tocar las barras. Proporción ancho/angosto 2,5:1.
    """
    x = 0.495 * mm
    alto_barras = 32 * mm * 0.5
    bc = createBarcodeDrawing("I2of5", value=codigo, checksum=0, bearers=0, barHeight=alto_barras, barWidth=x,
                              ratio=2.5, quiet=False, humanReadable=False)
    quiet = 10 * x
    marco = 2.4 * x
    ancho_nat = bc.width + 2 * quiet + 2 * marco
    alto_nat = alto_barras + 2 * marco
    texto_h = 4 * mm
    escala = ancho_pt / ancho_nat
    d = Drawing(ancho_pt, (alto_nat + texto_h) * escala)
    d.add(Rect(0, 0, ancho_pt, (alto_nat + texto_h) * escala, fillColor=colors.white, strokeColor=None))
    bc.translate((marco + quiet) * escala, (texto_h + marco) * escala)
    bc.scale(escala, escala)
    d.add(bc)
    mitad = marco / 2 * escala
    d.add(Rect(mitad, texto_h * escala + mitad, ancho_pt - 2 * mitad, alto_nat * escala - 2 * mitad,
               fillColor=None, strokeColor=colors.black, strokeWidth=marco * escala))
    from reportlab.graphics.shapes import String
    d.add(String(ancho_pt / 2, 1 * mm * escala, " ".join([codigo[0], codigo[1:3], codigo[3:8], codigo[8:13], codigo[13]]),
                 textAnchor="middle", fontName="Helvetica", fontSize=9 * escala))
    return d


def itf14_svg(codigo, ancho=260):
    return _limpiar_svg(renderSVG.drawToString(_itf14_drawing(codigo, ancho)))


def pdf_etiquetas_unidades(unidades, base_url):
    """Hoja A4 de etiquetas QR (3 × 8) para botellas o sacos serializados."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    ancho, alto = A4
    cols, filas = 3, 8
    w, h = (ancho - 20 * mm) / cols, (alto - 20 * mm) / filas
    for i, u in enumerate(unidades):
        pos = i % (cols * filas)
        if i and pos == 0:
            c.showPage()
        col, fila = pos % cols, pos // cols
        x, y = 10 * mm + col * w, alto - 10 * mm - (fila + 1) * h
        d = _qr_drawing(f"{base_url}/trazabilidad/{u.qr_token}/", h - 6 * mm)
        d.drawOn(c, x + 2 * mm, y + 3 * mm)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(x + h - 1 * mm, y + h - 9 * mm, u.serial)
        c.setFont("Helvetica", 6.5)
        c.drawString(x + h - 1 * mm, y + h - 14 * mm, u.lote.producto.nombre[:34])
        c.drawString(x + h - 1 * mm, y + h - 18 * mm, f"Lote {u.lote.codigo}")
        if u.sello_fiscal:
            c.drawString(x + h - 1 * mm, y + h - 22 * mm, f"Sello {u.sello_fiscal}")
    c.save()
    return buf.getvalue()


def pdf_etiquetas_cajas(cajas, base_url):
    """Etiquetas de caja (2 × 4 por hoja): ITF-14 + QR de la caja + lote, contenido y caducidad."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    ancho, alto = A4
    cols, filas = 2, 4
    w, h = (ancho - 20 * mm) / cols, (alto - 20 * mm) / filas
    for i, caja in enumerate(cajas):
        pos = i % (cols * filas)
        if i and pos == 0:
            c.showPage()
        col, fila = pos % cols, pos // cols
        x, y = 10 * mm + col * w, alto - 10 * mm - (fila + 1) * h
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.rect(x + 1 * mm, y + 1 * mm, w - 2 * mm, h - 2 * mm)
        lote, prod = caja.lote, caja.lote.producto
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x + 5 * mm, y + h - 9 * mm, prod.nombre[:30])
        c.setFont("Helvetica", 8)
        c.drawString(x + 5 * mm, y + h - 14 * mm, f"{caja.presentacion.descripcion} · {caja.unidades} unidades")
        c.drawString(x + 5 * mm, y + h - 19 * mm, f"Lote {lote.codigo}"
                     + (f" · Cad. {lote.fecha_caducidad:%d/%m/%Y}" if lote.fecha_caducidad else ""))
        c.setFont("Helvetica-Bold", 9)
        c.drawString(x + 5 * mm, y + h - 25 * mm, f"Caja {caja.codigo}")
        qr = _qr_drawing(f"{base_url}/trazabilidad/{caja.qr_token}/", 26 * mm)
        qr.drawOn(c, x + w - 31 * mm, y + h - 32 * mm)
        itf = _itf14_drawing(caja.itf14, w - 12 * mm)
        itf.drawOn(c, x + 5 * mm, y + 4 * mm)
    c.save()
    return buf.getvalue()
