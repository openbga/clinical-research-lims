from io import BytesIO

import pytest
from PIL import Image

from kits.barcodes import barcode_png


@pytest.mark.parametrize(
    ("code", "pattern"),
    [
        # Start B, K, Code C, 00 11 22 33 44 55, check 3, stop.
        (
            "K001122334455",
            "11010010000 10110001110 10111011110 11011001100 11000100100 11001110100 "
            "10100011000 10001101110 11101000110 10010011000 1100011101011",
        ),
        # Start B, C, Code C, 67 89 01 23 45 67, check 34, stop.
        (
            "C678901234567",
            "11010010000 10001000110 10111011110 10000101100 11011011110 11001101100 "
            "11101101110 10111011000 10000101100 10001011000 1100011101011",
        ),
    ],
)
def test_printed_bars_match_code_128_vectors(code, pattern):
    modules = "0" * 10 + pattern.replace(" ", "") + "0" * 10
    with Image.open(BytesIO(barcode_png(code))) as image:
        assert image.format == "PNG"
        scale, remainder = divmod(image.width, len(modules))
        assert scale and not remainder
        expected = b"".join(
            b"\x00" if bit == "1" else b"\xff" for bit in modules for _ in range(scale)
        )
        assert image.convert("L").tobytes() == expected * image.height


@pytest.mark.parametrize("code", ["", "A123456789012", "K١٢٣٤٥٦٧٨٩٠١٢", "C0001", "K0000000000012"])
def test_only_generated_code_format_is_accepted(code):
    with pytest.raises(ValueError):
        barcode_png(code)
