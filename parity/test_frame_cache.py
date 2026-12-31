"""Binary cache refuses stale or missing provenance instead of reusing a preview."""
import pathlib
import struct
import sys
import tempfile
import unittest
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'blender'))
from noisemaker_blender.runtime.frame_cache import FrameCache, CacheError


def provenance(**changes):
    result = dict(source='abc', inputs='input-v1', parameters='seed=7', frame=42,
                  subframe=0., fps=24., fps_base=1., origin_frame=1,
                  loop_seconds=10., offset=0., width=3, height=2, color_role='color',
                  alpha_mode='STRAIGHT', simulation='fixed:1/24;seed=7', mode='timeline')
    result.update(changes)
    return result


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = FrameCache(self.tmp.name)
        self.pixels = np.full((2, 3, 4), 2.125, np.float32)
        self.pixels[0, 0] = [-.25, .0005, 2.5, .5]

    def test_binary_round_trip_preserves_hdr_and_identity(self):
        path = self.cache.write(self.pixels, provenance())
        self.assertEqual(path.suffix, '.npy')
        np.testing.assert_array_equal(self.cache.read(provenance()), self.pixels)
        self.assertTrue(path.read_bytes().startswith(b'\x93NUMPY'))

    def test_missing_stale_and_free_run_never_fall_back(self):
        self.cache.write(self.pixels, provenance())
        for change in [dict(source='new'), dict(frame=43), dict(subframe=.5),
                       dict(inputs='changed'), dict(parameters='seed=8'), dict(width=5),
                       dict(simulation='fixed:1/60;seed=7'), dict(color_role='data')]:
            with self.assertRaises(CacheError):
                self.cache.read(provenance(**change))
        with self.assertRaises(CacheError):
            self.cache.write(self.pixels, provenance(mode='free_run'))

    def test_missing_identity_fields_and_wrong_shape_fail_before_write(self):
        p = provenance()
        del p['inputs']
        with self.assertRaises(CacheError):
            self.cache.write(self.pixels, p)
        with self.assertRaises(CacheError):
            self.cache.write(self.pixels[:, :1], provenance())
        self.assertEqual(list(pathlib.Path(self.tmp.name).iterdir()), [])

    def test_corrupt_payload_and_metadata_fail_closed(self):
        path = self.cache.write(self.pixels, provenance())
        path.write_bytes(path.read_bytes()[:-2] + b'xx')
        with self.assertRaises(CacheError):
            self.cache.read(provenance())
        self.cache.write(self.pixels, provenance())
        path.with_suffix('.json').write_text('{}')
        with self.assertRaises(CacheError):
            self.cache.read(provenance())

    def test_structured_session_identity_round_trips_typed_values(self):
        identity = provenance(parameters={'solid#0.color': (.2, .4, .6)},
                              inputs={'imageTex_step_0': 'sha256:abc'},
                              simulation={'fixed_step_seconds': None, 'step': 41})
        self.cache.write(self.pixels, identity)
        np.testing.assert_array_equal(self.cache.read(identity), self.pixels)

    def _rewrite_payload(self, path, payload, **metadata):
        """Replace the stored bytes and re-sign the sidecar so only structure is wrong."""
        import hashlib
        import json
        sidecar = path.with_suffix('.json')
        record = json.loads(sidecar.read_text())
        path.write_bytes(payload)
        record['sha256'] = hashlib.sha256(payload).hexdigest()
        record.update(metadata)
        sidecar.write_text(json.dumps(record))

    def test_structurally_invalid_payload_raises_cache_error(self):
        # A payload can match its sidecar hash and still not be a readable NPY
        # stream: empty, truncated, or a zip container. Each must fail closed
        # as CacheError. ``np.load`` dispatches on the magic string, so it
        # raised EOFError / BadZipFile past the handler instead.
        good = self.cache.write(self.pixels, provenance()).read_bytes()
        for label, payload in (('empty', b''), ('truncated', good[:-8]),
                               ('header-only', good[:80]),
                               ('zip-container', b'PK\x03\x04' + b'\0' * 40)):
            with self.subTest(case=label):
                path = self.cache.write(self.pixels, provenance())
                self._rewrite_payload(path, payload)
                with self.assertRaises(CacheError):
                    self.cache.read(provenance())
        # The reader still accepts exactly what the writer produced, so the
        # structural check above is not satisfied by refusing everything.
        self.cache.write(self.pixels, provenance())
        np.testing.assert_array_equal(self.cache.read(provenance()), self.pixels)

    def test_non_numeric_pixels_are_a_cache_error_not_a_conversion_error(self):
        # write() validates the array before it touches the directory, so a
        # non-numeric buffer has to surface as CacheError, not the array
        # constructor's ValueError/TypeError. A Python int too large to
        # represent as float32 raises OverflowError from the conversion, which
        # is neither of those types.
        for label, pixels in (('string', [['a']]), ('object', [[object()]]),
                              ('ragged', [[1.0, 2.0, 3.0], [4.0]]),
                              ('huge-int', [[[10 ** 400] * 4]])):
            with self.subTest(case=label):
                with self.assertRaises(CacheError):
                    self.cache.write(pixels, provenance())
        self.assertEqual(list(pathlib.Path(self.tmp.name).iterdir()), [])

    def test_dimensions_must_be_plain_positive_ints(self):
        # bool is an int subclass and 3.0 compares equal to 3; neither is a
        # usable frame dimension, and both must be refused before any write.
        for change in (dict(width=True), dict(height=False), dict(width=3.0),
                       dict(width=0), dict(height=-2)):
            with self.subTest(change=change):
                with self.assertRaises(CacheError):
                    self.cache.write(self.pixels, provenance(**change))
        self.assertEqual(list(pathlib.Path(self.tmp.name).iterdir()), [])

    def test_unserializable_identity_is_a_cache_error(self):
        # allow_nan=False means a NaN parameter is not cacheable provenance;
        # it must be reported as CacheError rather than leaking ValueError.
        with self.assertRaises(CacheError):
            self.cache.write(self.pixels,
                             provenance(parameters={'solid#0.color': (float('nan'), 0., 0.)}))

    def _rewrite_header(self, path, mutate):
        """Rewrite the NPY header text and re-sign, so only the header is wrong."""
        payload = path.read_bytes()
        hlen = struct.unpack('<H', payload[8:10])[0]
        header = mutate(payload[10:10 + hlen])
        # The length field is rewritten, so a header of any size still frames
        # exactly the payload bytes after it.
        framed = payload[:8] + struct.pack('<H', len(header)) + header
        return self._rewrite_payload(path, framed + payload[10 + hlen:])

    def test_header_must_describe_a_c_order_float32_rgba_frame(self):
        # A payload can carry a valid hash and a *parseable* header that names
        # another array: a different shape (including a hostile one), another
        # dtype, or Fortran order. Each would reinterpret the same bytes as a
        # different image, so read() validates the declared header before
        # numpy allocates the array.
        cases = {'different-shape': (b"shape': (2, 3, 4)", b"shape': (2, 3, 5)"),
                 'hostile-shape': (b"shape': (2, 3, 4)", b"shape': (1e8, 1e8, 4)"),
                 'int64-dtype': (b"'descr': '<f4'", b"'descr': '<i8'"),
                 'fortran-order': (b'False', b'True ')}
        for label, (old, new) in cases.items():
            with self.subTest(case=label):
                path = self.cache.write(self.pixels, provenance())
                self._rewrite_header(path, lambda text: text.replace(old, new))
                with self.assertRaises(CacheError):
                    self.cache.read(provenance())
        # The padded header text is validated, not merely the sidecar.
        self.cache.write(self.pixels, provenance())
        np.testing.assert_array_equal(self.cache.read(provenance()), self.pixels)

    def test_a_fortran_ordered_input_still_round_trips(self):
        # write() accepts any array-like: an F-contiguous float32 frame would
        # be saved with fortran_order=True, which read() refuses (the same
        # bytes under that header are a different image). Normalizing on write
        # keeps "write succeeded" and "read works" the same claim, and the
        # stored layout stays the C-order one the header check names.
        fortran = np.asfortranarray(self.pixels)
        self.assertTrue(fortran.flags['F_CONTIGUOUS'])
        path = self.cache.write(fortran, provenance())
        self.assertIn(b"'fortran_order': False", path.read_bytes())
        np.testing.assert_array_equal(self.cache.read(provenance()), self.pixels)

    def test_payload_must_be_exactly_the_size_the_header_declares(self):
        # A hash-matching payload with extra bytes past the declared frame is
        # not the frame it claims to be; accepting it would let trailing junk
        # (or a concatenated second payload) ride along under a valid hash.
        for label, extra in (('trailing-bytes', b'\0' * 64), ('one-byte', b'\0')):
            with self.subTest(case=label):
                path = self.cache.write(self.pixels, provenance())
                self._rewrite_payload(path, path.read_bytes() + extra)
                with self.assertRaises(CacheError):
                    self.cache.read(provenance())
        self.cache.write(self.pixels, provenance())
        np.testing.assert_array_equal(self.cache.read(provenance()), self.pixels)

    def test_unparseable_header_raises_cache_error(self):
        # The header is parsed by Python's tokenizer, so an unterminated string
        # literal escapes np.lib.format.read_array as tokenize.TokenError --
        # not a ValueError -- past the CacheError handler. Same length, so the
        # stream stays the size the hash covers.
        path = self.cache.write(self.pixels, provenance())
        self._rewrite_header(path, lambda text: text.replace(b"'<f4'", b"'<f4"))
        with self.assertRaises(CacheError):
            self.cache.read(provenance())
        # A header that is not a dictionary at all fails the same way.
        path = self.cache.write(self.pixels, provenance())
        self._rewrite_header(path, lambda text: b' ' * len(text))
        with self.assertRaises(CacheError):
            self.cache.read(provenance())

    def test_shape_wider_than_int64_is_a_cache_error(self):
        # The payload hash matches, the header parses, and the declared shape
        # is exactly the one the identity names -- the only unusual property
        # is that 4 * width does not fit in int64. The expected byte count was
        # computed with numpy's int64 product, so the comparison overflowed
        # instead of failing closed.
        import hashlib
        import json
        from noisemaker_blender.runtime.frame_cache import _identity
        width = 10 ** 20
        identity = provenance(width=width)
        _, key = _identity(identity)
        text = ("{'descr': '<f4', 'fortran_order': False, 'shape': (2, %d, 4), }\n"
                % width).encode()
        payload = b'\x93NUMPY' + bytes([1, 0]) + struct.pack('<H', len(text)) + text
        path = pathlib.Path(self.tmp.name) / (key + '.npy')
        path.write_bytes(payload)
        path.with_suffix('.json').write_text(json.dumps(
            dict(version=1, identity=identity,
                 sha256=hashlib.sha256(payload).hexdigest(),
                 shape=[2, width, 4], dtype='float32')))
        with self.assertRaises(CacheError):
            self.cache.read(identity)

    def test_preflight_checks_all_requested_frames(self):
        self.cache.write(self.pixels, provenance())
        with self.assertRaises(CacheError):
            self.cache.validate([provenance(), provenance(frame=43)])
        self.cache.write(self.pixels, provenance(frame=43))
        self.assertEqual(len(self.cache.validate([provenance(), provenance(frame=43)])), 2)


if __name__ == '__main__':
    unittest.main()
