"""Code 128 labels for generated kit and container identifiers."""

import re
from io import BytesIO

from PIL import Image

# ISO/IEC 15417, Code 128. Indexed by symbol value, alternating widths in
# modules starting with a black bar. Stop includes the final two-module bar.
_WIDTHS = """
212222 222122 222221 121223 121322 131222 122213 122312 132212 221213
221312 231212 112232 122132 122231 113222 123122 123221 223211 221132
221231 213212 223112 312131 311222 321122 321221 312212 322112 322211
212123 212321 232121 111323 131123 131321 112313 132113 132311 211313
231113 231311 112133 112331 132131 113123 113321 133121 313121 211331
231131 213113 213311 213131 311123 311321 331121 312113 312311 332111
314111 221411 431111 111224 111422 121124 121421 141122 141221 112214
112412 122114 122411 142112 142211 241211 221114 413111 241112 134111
111242 121142 121241 114212 124112 124211 411212 421112 421211 212141
214121 412121 111143 111341 131141 114113 114311 411113 411311 113141
114131 311141 411131 211412 211214 211232 2331112
""".split()
_START_B = 104
_SWITCH_C = 99
_STOP = 106
_MODULE = 4  # Pixels per narrow bar
_QUIET = 10  # White modules on each side


def barcode_png(code: str) -> bytes:
    """Encode the prefix in set B, then each pair of digits in set C."""
    if not re.fullmatch(r"[KC][0-9]{12}", code):
        raise ValueError("Expected a kit or container code.")

    data = [ord(code[0]) - 32, _SWITCH_C]
    data.extend(int(code[i : i + 2]) for i in range(1, len(code), 2))
    check = (_START_B + sum(i * value for i, value in enumerate(data, 1))) % 103
    symbols = [_START_B, *data, check, _STOP]

    widths = [int(w) for symbol in symbols for w in _WIDTHS[symbol]]
    width = (2 * _QUIET + sum(widths)) * _MODULE
    image = Image.new("1", (width, 32 * _MODULE), "white")
    x = _QUIET * _MODULE
    for i, modules in enumerate(widths):
        end = x + modules * _MODULE
        if i % 2 == 0:
            image.paste(0, (x, 0, end, image.height))
        x = end

    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
