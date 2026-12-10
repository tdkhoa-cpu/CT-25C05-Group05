"""Read text from lecture files while preserving source page numbers."""

from io import BytesIO
from zipfile import ZipFile

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pypdf import PdfReader


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_EXPANDED_PPTX_BYTES = 100 * 1024 * 1024
MAX_PAGES = 300


def _slide_text(shapes):
    for shape in shapes:
        if shape.has_text_frame:
            yield shape.text
        elif shape.has_table:
            for row in shape.table.rows:
                yield " ".join(cell.text for cell in row.cells)
        elif shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _slide_text(shape.shapes)


def extract_page_text(raw: bytes, file_type: str) -> list[str]:
    if file_type == "PDF":
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDF files are unsupported.")
        if len(reader.pages) > MAX_PAGES:
            raise ValueError(f"Slide files must have at most {MAX_PAGES} pages.")
        return [(page.extract_text() or "").strip() for page in reader.pages]

    with ZipFile(BytesIO(raw)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_EXPANDED_PPTX_BYTES:
            raise ValueError("PPTX exceeds the expanded size limit.")
    slides = Presentation(BytesIO(raw)).slides
    if len(slides) > MAX_PAGES:
        raise ValueError(f"Slide files must have at most {MAX_PAGES} pages.")
    return ["\n".join(_slide_text(slide.shapes)).strip() for slide in slides]
