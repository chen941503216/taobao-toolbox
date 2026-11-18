"""Real OCR regression using the table visible in the user's reported screenshot."""
import unittest
from pathlib import Path
from unittest.mock import patch

from sizechart.ocr_engine import run_ocr
from sizechart.parse_chart import parse_image

IMAGE = Path(__file__).parent / 'fixtures' / 'reported-upright.png'


class OcrRecoveryTests(unittest.TestCase):
    def test_upright_chart_keeps_90_instead_of_rotating_it_to_06(self):
        chart = parse_image(str(IMAGE))
        self.assertEqual(chart.headers, ['尺寸', '身高', '体重', '腰围', '臀围', '摆围', '裙长'])
        self.assertEqual([r[0] for r in chart.rows], ['XS', 'S', 'M', 'L', 'XL', '2XL'])
        self.assertEqual(chart.rows[2][-1], '90')

    def test_missing_height_header_and_l_are_read_from_original_pixels(self):
        detected = [item for item in run_ocr(str(IMAGE)) if item.text not in {'身高', 'L'}]
        with patch('sizechart.table_reconstruct.run_ocr', return_value=detected):
            chart = parse_image(str(IMAGE))
        self.assertEqual(chart.headers[1], '身高')
        self.assertEqual(chart.rows[3], ['L', '165-170', '57.5-65', '70', '106', '117', '90.5'])

    def test_no_text_in_region_is_left_empty(self):
        from sizechart.ocr_engine import recognize_regions
        self.assertEqual(recognize_regions(str(IMAGE), [(0, 0, 40, 60)]), [''])


if __name__ == '__main__':
    unittest.main()


def test_horizontal_upright_chart_and_missing_header_are_read_from_pixels(tmp_path):
    from PIL import Image
    # Rearrange actual screenshot cells without rotating their text.
    with Image.open(IMAGE) as original:
        horizontal = Image.new('RGB', (7 * 180, 7 * 80), original.getpixel((50, 100)))
        for r, cy in enumerate([110, 191, 273, 355, 437, 519, 600]):
            for c, cx in enumerate([154, 338, 575, 813, 1050, 1288, 1526]):
                cell = original.crop((cx - 75, cy - 32, cx + 75, cy + 32))
                horizontal.paste(cell, (r * 180 + 15, c * 80 + 8))
        image_path = tmp_path / 'horizontal.png'
        horizontal.save(image_path)
    expected = parse_image(str(IMAGE))
    chart = parse_image(str(image_path))
    assert chart.headers == expected.headers
    assert chart.rows == expected.rows
    detected = [item for item in run_ocr(str(image_path)) if item.text not in {'身高', 'L'}]
    with patch('sizechart.table_reconstruct.run_ocr', return_value=detected):
        recovered = parse_image(str(image_path))
    assert recovered.headers == expected.headers
    assert recovered.rows == expected.rows


def test_exif_normalized_input_uses_same_pixels_for_detection_and_recovery(tmp_path):
    from PIL import Image, ImageOps
    # GUI owns EXIF normalization; both OCR stages receive one normalized image.
    raw = tmp_path / 'camera.png'
    with Image.open(IMAGE) as original:
        rotated = original.transpose(Image.Transpose.ROTATE_90)
        exif = rotated.getexif()
        exif[274] = 6
        rotated.save(raw, exif=exif)
    original_bytes = raw.read_bytes()
    normalized_path = tmp_path / 'normalized.png'
    with Image.open(raw) as camera:
        ImageOps.exif_transpose(camera).save(normalized_path)
    detected = [item for item in run_ocr(str(normalized_path)) if item.text not in {'身高', 'L'}]
    with patch('sizechart.table_reconstruct.run_ocr', return_value=detected):
        chart = parse_image(str(normalized_path))
    assert chart.headers == ['尺寸', '身高', '体重', '腰围', '臀围', '摆围', '裙长']
    assert chart.rows[2][-1] == '90'
    assert chart.rows[3] == ['L', '165-170', '57.5-65', '70', '106', '117', '90.5']
    assert raw.read_bytes() == original_bytes
