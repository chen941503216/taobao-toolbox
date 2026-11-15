"""One Tk-free pipeline for fresh OCR and its display previews."""
import io
from pathlib import Path
import tempfile

from toolbox.compat import setup_legacy_paths

setup_legacy_paths()
from sizechart.image_crop import corrected_image, validate_processing
from sizechart.weight_conversion import convert_weight_to_kg


def _preview(image):
    image = image.copy()
    image.thumbnail((900, 420))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def chart_previews(screenshot, crop_box=None):
    image = corrected_image(screenshot)
    selected = image.crop(crop_box) if crop_box is not None else image
    return {"image_size": image.size, "source_preview_png": _preview(image),
            "preview_png": _preview(selected)}


def recognize_chart(screenshot, parser, *, crop_box=None, weight_jin_to_kg=False, temporary_dir=None):
    image = corrected_image(screenshot)
    processing = validate_processing({"version": 1, "crop_box": crop_box,
                                      "weight_jin_to_kg": weight_jin_to_kg}, image.size)
    selected = image.crop(processing["crop_box"]) if crop_box is not None else image
    prefix = ".sizechart-ocr-" if temporary_dir is not None else "sizechart-ocr-"
    with tempfile.TemporaryDirectory(prefix=prefix, dir=temporary_dir) as temporary:
        path = Path(temporary) / "ocr.png"
        selected.save(path, format="PNG")
        chart = parser(str(path))
    if weight_jin_to_kg:
        chart = convert_weight_to_kg(chart)
    return {"chart": chart, "image_size": image.size, "preview_png": _preview(selected),
            "source_preview_png": _preview(image), "processing": processing}
