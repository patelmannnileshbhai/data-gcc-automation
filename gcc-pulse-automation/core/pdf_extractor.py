from io import BytesIO
from pypdf import PdfReader

def extract_pdf_lines(content, max_pages=15):
    try:
        reader = PdfReader(BytesIO(content))
        lines = []

        for page in reader.pages[:max_pages]:
            text = page.extract_text() or ""
            lines.extend(
                line.strip()
                for line in text.splitlines()
                if line.strip()
            )

        return lines

    except Exception:
        return []
