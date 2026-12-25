import unittest

from fastapi import HTTPException

from main import (
    MAX_GRID_CELLS,
    inspect_image_header,
    safe_prefix,
    validate_image_dimensions,
)


class TestUploadValidation(unittest.TestCase):
    def test_accepts_png_header(self):
        data = (
            bytes([137, 80, 78, 71, 13, 10, 26, 10])
            + bytes(4)
            + b"IHDR"
            + (640).to_bytes(4, "big")
            + (480).to_bytes(4, "big")
            + bytes(8)
        )
        media_type, width, height = inspect_image_header(data)
        self.assertEqual(media_type, "image/png")
        self.assertEqual((width, height), (640, 480))

    def test_accepts_jpeg_header(self):
        data = bytes([255, 216, 255, 192, 0, 7, 8, 0, 10, 0, 20])
        media_type, width, height = inspect_image_header(data)
        self.assertEqual(media_type, "image/jpeg")
        self.assertEqual((width, height), (20, 10))

    def test_rejects_unknown_image_header(self):
        with self.assertRaises(HTTPException):
            inspect_image_header(b"not an image")

    def test_rejects_oversized_pixel_count(self):
        with self.assertRaises(HTTPException):
            validate_image_dimensions(8192, 8192)

    def test_accepts_dimension_boundary(self):
        validate_image_dimensions(4000, 4000)

    def test_sanitizes_zip_prefix(self):
        self.assertEqual(safe_prefix("../../unsafe name"), "unsafe_name")
        self.assertEqual(safe_prefix(""), "asset")

    def test_grid_limit_is_positive(self):
        self.assertEqual(MAX_GRID_CELLS, 256)


if __name__ == "__main__":
    unittest.main()
