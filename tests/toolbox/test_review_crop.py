"""Canvas crop coordinates must refer to the original image pixels."""
import importlib
import unittest


class CropGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.crop = importlib.import_module('toolbox.gui.crop_dialog')
        except ModuleNotFoundError:
            cls.crop = None

    def select(self, start, end, image=(1000, 500), canvas=(800, 600)):
        self.assertIsNotNone(self.crop, 'crop dialog geometry is not implemented')
        return self.crop.crop_from_drag(start, end, image, canvas)

    def test_letterbox_offsets_are_removed(self):
        # 1000x500 fits at (0, 100), displayed as 800x400.
        self.assertEqual(self.select((80, 140), (720, 460)), (100, 50, 900, 450))

    def test_portrait_image_has_horizontal_letterbox(self):
        self.assertEqual(self.select((300, 60), (480, 540), image=(500, 1000)),
                         (83, 100, 384, 900))

    def test_dpi_scaling_does_not_change_original_pixels(self):
        self.assertEqual(self.select((160, 280), (1440, 920), canvas=(1600, 1200)),
                         (100, 50, 900, 450))

    def test_reverse_drag_is_normalized(self):
        self.assertEqual(self.select((720, 460), (80, 140)), (100, 50, 900, 450))

    def test_drag_end_is_clamped_to_image_edges(self):
        self.assertEqual(self.select((400, 300), (900, 700)), (500, 250, 1000, 500))
        self.assertEqual(self.select((400, 300), (-100, -100)), (0, 0, 500, 250))

    def test_start_in_letterbox_is_rejected(self):
        self.assertIsNone(self.select((20, 20), (700, 400)))
        self.assertIsNone(self.select((-1, 200), (700, 400)))

    def test_click_and_small_crop_are_rejected_in_original_pixel_units(self):
        self.assertIsNone(self.select((100, 150), (100, 150)))
        self.assertIsNone(self.select((100, 150), (104, 250)))
        self.assertEqual(self.select((100, 100), (108, 108), image=(1000, 1000), canvas=(1000, 1000)),
                         (100, 100, 108, 108))

    def test_cancelled_or_absent_drag_does_not_select_full_image(self):
        self.assertIsNone(self.select(None, (700, 400)))
        self.assertIsNone(self.select((80, 140), None))

    def test_initial_zero_size_canvas_is_not_a_crop(self):
        self.assertIsNone(self.select((0, 0), (100, 100), canvas=(0, 0)))


if __name__ == '__main__':
    unittest.main()
