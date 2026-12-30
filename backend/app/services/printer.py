"""Prints an invoice on the business's Brother printer, which prints what is emailed to it
(Brother Email Print). The email is sent by the Gmail relay (services/relay.py). The printer's
address lives in the relay script, so a print request can't be sent anywhere else."""

import base64
import io

import pymupdf
from PIL import Image

from . import relay

# A4 in PDF points (1/72 inch), with a small white margin around the invoice.
A4_W, A4_H = 595, 842
MARGIN = 18
# An image up to this much taller than an A4 page is shrunk onto one page instead of split.
ONE_PAGE_SLACK = 1.15


def invoice_pdf(pngs: list[bytes]) -> bytes:
    """The stored invoice images as one A4 PDF, each invoice starting on its own page."""
    doc = pymupdf.open()
    try:
        for png in pngs:
            _add_invoice(doc, png)
        return doc.tobytes(deflate=True)
    finally:
        doc.close()


def _add_invoice(doc: pymupdf.Document, png: bytes) -> None:
    """Several pages stacked in one image (see invoices.pdf_to_png) are split back into pages at
    A4 height."""
    with Image.open(io.BytesIO(png)) as img:
        sheet = img.convert("RGB")
    box_w, box_h = A4_W - 2 * MARGIN, A4_H - 2 * MARGIN
    page_px = round(sheet.width * box_h / box_w)  # one A4 page's height, in image pixels
    if sheet.height <= page_px * ONE_PAGE_SLACK:
        slices = [sheet]
    else:
        slices = [sheet.crop((0, y, sheet.width, min(y + page_px, sheet.height))) for y in range(0, sheet.height, page_px)]

    for part in slices:
        scale = min(box_w / part.width, box_h / part.height)
        w, h = part.width * scale, part.height * scale
        x = (A4_W - w) / 2
        page = doc.new_page(width=A4_W, height=A4_H)
        buf = io.BytesIO()
        part.save(buf, "PNG", optimize=True)
        page.insert_image(pymupdf.Rect(x, MARGIN, x + w, MARGIN + h), stream=buf.getvalue())


def send_to_printer(pngs: list[bytes], filename: str, subject: str) -> None:
    """Email the invoices, as one PDF, to the printer through the Gmail relay. Raises relay.RelayError."""
    relay.post(
        {
            "subject": subject,
            "filename": filename,
            "pdf": base64.b64encode(invoice_pdf(pngs)).decode("ascii"),
        },
        failed="שליחה למדפסת נכשלה",
    )
