"""Bit-exact shared PCG hash, random, and lattice helpers matching shared/hash.glsl.

Implements all 14 ``nm_*`` functions using 32-bit unsigned/signed integer
arithmetic and IEEE-754 single-precision float conversion so CPU outputs agree
bit-for-bit with GPU shader invocations and ``parity/fixtures/hash_bitexact.json``.
"""

from __future__ import annotations

import math
import struct

_U32_MASK = 0xFFFFFFFF
_I32_MIN = -2147483648
_I32_MAX = 2147483647


def _u32(v: int) -> int:
    return int(v) & _U32_MASK


def _i32(v: int) -> int:
    u = int(v) & _U32_MASK
    return u - 0x100000000 if u >= 0x80000000 else u


def _f32(v: float) -> float:
    return struct.unpack("<f", struct.pack("<f", float(v)))[0]


def nm_hash_u32(u: int) -> int:
    state = _u32(_u32(u) * 747796405 + 2891336453)
    shift = ((state >> 28) + 4) & 31
    word = _u32(((state >> shift) ^ state) * 277803737)
    return _u32((word >> 22) ^ word)


def nm_hash_uvec2(x: int, y: int) -> int:
    return nm_hash_u32(_u32(x) ^ nm_hash_u32(y))


def nm_hash_uvec3(x: int, y: int, z: int) -> int:
    return nm_hash_u32(_u32(x) ^ nm_hash_u32(_u32(y) ^ nm_hash_u32(z)))


def nm_hash_uvec4(x: int, y: int, z: int, w: int) -> int:
    return nm_hash_u32(_u32(x) ^ nm_hash_u32(_u32(y) ^ nm_hash_u32(_u32(z) ^ nm_hash_u32(w))))


def nm_pcg3d(x: int, y: int, z: int) -> tuple[int, int, int]:
    vx = _u32(_u32(x) * 1664525 + 1013904223)
    vy = _u32(_u32(y) * 1664525 + 1013904223)
    vz = _u32(_u32(z) * 1664525 + 1013904223)
    vx = _u32(vx + _u32(vy * vz))
    vy = _u32(vy + _u32(vz * vx))
    vz = _u32(vz + _u32(vx * vy))
    vx = _u32(vx ^ (vx >> 16))
    vy = _u32(vy ^ (vy >> 16))
    vz = _u32(vz ^ (vz >> 16))
    vx = _u32(vx + _u32(vy * vz))
    vy = _u32(vy + _u32(vz * vx))
    vz = _u32(vz + _u32(vx * vy))
    return (vx, vy, vz)


def nm_hash_to_unorm(h: int) -> float:
    return _f32(float(_u32(h) >> 8) * (1.0 / 16777216.0))


def nm_seed_u32(seed: int) -> int:
    return _u32(seed)


def nm_rand_u32(seed: int, index: int) -> int:
    return nm_hash_uvec2(seed, index)


def nm_rand_f32(seed: int, index: int) -> float:
    return nm_hash_to_unorm(nm_rand_u32(seed, index))


def nm_lattice_i32(x: float) -> int:
    return _i32(math.floor(_f32(x)))


def nm_lattice_ivec2(x: float, y: float) -> tuple[int, int]:
    return (nm_lattice_i32(x), nm_lattice_i32(y))


def nm_lattice_ivec3(x: float, y: float, z: float) -> tuple[int, int, int]:
    return (nm_lattice_i32(x), nm_lattice_i32(y), nm_lattice_i32(z))


def nm_cell_hash2(cx: int, cy: int, seed: int) -> int:
    return nm_hash_uvec3(_u32(cx), _u32(cy), _u32(seed))


def nm_cell_hash3(cx: int, cy: int, cz: int, seed: int) -> int:
    return nm_hash_uvec4(_u32(cx), _u32(cy), _u32(cz), _u32(seed))
