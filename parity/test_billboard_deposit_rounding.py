"""Billboard deposit rounding (upstream 8ba21378, v1.5.57).

The reference rounds the billboard deposit fragment output to a fixed mantissa
before the blend unit sees it, so both backends blend identical texels. The
add-on vendors the reference body, so its deposit.frag must carry the same
rounding with the same constants, applied at the same place.
"""

import re
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHADER = ROOT / "blender/noisemaker_blender/shaders/effects/render/pointsBillboardRender/deposit.frag"


def round_mantissa(value, bias, mask):
    bits = struct.unpack("<I", struct.pack("<f", value))[0]
    rounded = (bits + bias) & mask
    return struct.unpack("<f", struct.pack("<I", rounded))[0]


class BillboardDepositRoundingTests(unittest.TestCase):
    def setUp(self):
        self.source = SHADER.read_text(encoding="utf-8")

    def test_deposit_rounds_its_output_through_round_mantissa(self):
        self.assertRegex(self.source, r"\bvec4 roundMantissa\(vec4 color\)")
        self.assertRegex(self.source, r"(?m)^\s*fragColor = roundMantissa\(color\);")
        writes = re.findall(r"fragColor\s*=", self.source)
        self.assertEqual(len(writes), 1, "deposit must write fragColor once, rounded")

    def test_round_mantissa_uses_the_reference_bias_and_mask(self):
        biases = re.findall(r"floatBitsToUint\(color\.[xyzw]\) \+ (0x[0-9A-Fa-f]+)u", self.source)
        masks = re.findall(r"& (0x[0-9A-Fa-f]+)u", self.source)
        self.assertEqual(len(biases), 4, "every channel rounds with the bias")
        self.assertEqual(len(masks), 4, "every channel rounds with the mask")
        self.assertEqual(set(biases), {"0x400"})
        self.assertEqual(set(masks), {"0xFFFFF800"})

        bias = int("0x400", 16)
        mask = int("0xFFFFF800", 16)

        # The 10 masked bits separate texels that the blend unit must equate.
        low = struct.unpack("<f", struct.pack("<I", struct.unpack("<I", struct.pack("<f", 0.5))[0] + 1))[0]
        self.assertNotEqual(low, 0.5)
        self.assertEqual(round_mantissa(low, bias, mask), round_mantissa(0.5, bias, mask))

        # The bias rounds rather than truncates: a value in the upper half of a
        # bucket moves up, one in the lower half stays, and values above the
        # mask keep their distance.
        base = struct.unpack("<I", struct.pack("<f", 0.5))[0]
        upper = struct.unpack("<f", struct.pack("<I", base + 0x600))[0]
        lower = struct.unpack("<f", struct.pack("<I", base + 0x200))[0]
        self.assertEqual(round_mantissa(upper, bias, mask), struct.unpack("<f", struct.pack("<I", base + 0x800))[0])
        self.assertEqual(round_mantissa(lower, bias, mask), struct.unpack("<f", struct.pack("<I", base))[0])


if __name__ == "__main__":
    unittest.main()
