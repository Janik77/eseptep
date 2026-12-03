"""Coverage for strict CAD-plan PDF intake without any provider calls."""

import hashlib
import io
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import NameObject

from .forms import ProjectUploadForm
from .plan_analysis import pages
from .plan_pdf import read_plan_pdf


def cad_fixture(first="/PageMode", second="/PageView"):
    w = PdfWriter()
    w.add_blank_page(width=842, height=1191).rotate(270)
    w.root_object[NameObject(first)] = NameObject("/UseOC")
    w.root_object[NameObject(second)] = NameObject("/UseOutlines")
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


class PlanPdfCompatibilityTests(SimpleTestCase):
    def test_rotated_cad_pdf_keeps_original_and_rasterizes_upright(self):
        raw = cad_fixture().replace(b"/PageView /UseOutlines", b"/PageMode /UseOutlines", 1)
        with self.assertRaises(PdfReadError):
            len(PdfReader(io.BytesIO(raw), strict=True).pages)
        for analysis in (False, True):
            f = ProjectUploadForm(files={"file": SimpleUploadedFile("drawing.pdf", raw)}, for_analysis=analysis)
            self.assertTrue(f.is_valid(), f.errors)
            self.assertEqual(f.cleaned_data["file"].read(), raw)
            self.assertEqual(f.source_sha256, hashlib.sha256(raw).hexdigest())
        _, frames = pages(SimpleNamespace(file=SimpleNamespace(name="drawing.pdf")), raw)
        with Image.open(io.BytesIO(frames[0][0])) as preview:
            self.assertGreater(preview.width, preview.height)

    def test_other_duplicate_key_still_raises(self):
        raw = cad_fixture(first="/PageView", second="/PageMode").replace(
            b"/PageMode /UseOutlines", b"/PageView /UseOutlines", 1
        )
        with self.assertRaises(PdfReadError):
            read_plan_pdf(raw)

    def test_clean_pdf_is_not_rewritten(self):
        raw = cad_fixture()
        reader, normalized = read_plan_pdf(raw)
        self.assertEqual(len(reader.pages), 1)
        self.assertEqual(normalized, raw)
