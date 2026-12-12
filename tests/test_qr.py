"""Tests for the dependency-free QR encoder (``going_dark.qr``).

The main check is a round trip through a small, separately written QR
*reader* (``decode_modules`` below): format information, unmasking, zig-zag
placement, de-interleaving, Reed-Solomon syndromes and byte-mode parsing.

The reader is itself validated by decoding symbols produced by ``segno``, a
widely used independent encoder (when installed). A matrix-for-matrix
comparison with segno is *not* used: segno inserts an extra 0x00 codeword
after the terminator, so the two encoders' pad codewords legitimately differ
while both symbols decode to the same data.

Not covered: scanning a printed or on-screen code with a real phone camera.
"""

from __future__ import annotations

import random
import xml.etree.ElementTree as ET

import pytest

from going_dark import qr

# ---------------------------------------------------------------------- #
# Independent reader
# ---------------------------------------------------------------------- #
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _syndromes_zero(block: list[int], ecc_len: int) -> bool:
    for k in range(ecc_len):
        acc = 0
        root = _EXP[k]
        for c in block:  # Horner, highest power first
            acc = _gf_mul(acc, root) ^ c
        if acc:
            return False
    return True


def _format_codeword(ecl_bits: int, mask: int) -> int:
    data = (ecl_bits << 3) | mask
    rem = data << 10
    for i in range(14, 9, -1):
        if rem >> i & 1:
            rem ^= 0x537 << (i - 10)
    return ((data << 10) | rem) ^ 0x5412


_ECL_FROM_BITS = {1: "L", 0: "M", 3: "Q", 2: "H"}
_VALID_FORMATS = {_format_codeword(e, m): (_ECL_FROM_BITS[e], m) for e in range(4) for m in range(8)}

_ISO_MASKS = (  # i = row (y), j = column (x), as written in ISO/IEC 18004
    lambda i, j: (i + j) % 2 == 0,
    lambda i, j: i % 2 == 0,
    lambda i, j: j % 3 == 0,
    lambda i, j: (i + j) % 3 == 0,
    lambda i, j: (i // 2 + j // 3) % 2 == 0,
    lambda i, j: (i * j) % 2 + (i * j) % 3 == 0,
    lambda i, j: ((i * j) % 2 + (i * j) % 3) % 2 == 0,
    lambda i, j: ((i + j) % 2 + (i * j) % 3) % 2 == 0,
)


def _function_map(version: int) -> list[list[bool]]:
    n = version * 4 + 17
    fn = [[False] * n for _ in range(n)]

    def mark(x0, y0, w, h):
        for y in range(max(0, y0), min(n, y0 + h)):
            for x in range(max(0, x0), min(n, x0 + w)):
                fn[y][x] = True

    mark(0, 0, 9, 9)            # finder + separator + format (top-left)
    mark(n - 8, 0, 8, 9)        # top-right
    mark(0, n - 8, 9, 8)        # bottom-left (includes the dark module)
    mark(6, 0, 1, n)            # timing
    mark(0, 6, n, 1)
    pos = qr.alignment_positions(version)
    for i, px in enumerate(pos):
        for j, py in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue
            mark(px - 2, py - 2, 5, 5)
    if version >= 7:
        mark(n - 11, 0, 3, 6)
        mark(0, n - 11, 6, 3)
    return fn


def decode_modules(modules: list[list[bool]]) -> bytes:
    """Decode a byte-mode QR symbol given as ``modules[y][x]`` (no quiet zone)."""
    n = len(modules)
    assert all(len(row) == n for row in modules)
    version = (n - 17) // 4
    assert 1 <= version <= 40 and version * 4 + 17 == n

    def bit(x, y):
        return 1 if modules[y][x] else 0

    fmt1 = 0
    for i in range(6):
        fmt1 |= bit(8, i) << i
    fmt1 |= bit(8, 7) << 6 | bit(8, 8) << 7 | bit(7, 8) << 8
    for i in range(9, 15):
        fmt1 |= bit(14 - i, 8) << i
    fmt2 = 0
    for i in range(8):
        fmt2 |= bit(n - 1 - i, 8) << i
    for i in range(8, 15):
        fmt2 |= bit(8, n - 15 + i) << i
    assert fmt1 == fmt2, "the two format-information copies disagree"
    assert fmt1 in _VALID_FORMATS, "format information is not a valid BCH codeword"
    ecl, mask = _VALID_FORMATS[fmt1]
    assert modules[n - 8][8], "dark module missing"

    fn = _function_map(version)
    bits = []
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        upward = ((right + 1) & 2) == 0
        for vert in range(n):
            y = n - 1 - vert if upward else vert
            for x in (right, right - 1):
                if not fn[y][x]:
                    bits.append(bit(x, y) ^ int(_ISO_MASKS[mask](y, x)))
        right -= 2
    codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits) // 8 * 8, 8)]

    idx = qr.ECC_LEVELS[ecl][0]
    num_blocks = qr._NUM_ERROR_CORRECTION_BLOCKS[idx][version]
    ecc_len = qr._ECC_CODEWORDS_PER_BLOCK[idx][version]
    total = len(codewords)
    short_len = total // num_blocks
    num_short = num_blocks - total % num_blocks
    data_lens = [short_len - ecc_len + (0 if b < num_short else 1) for b in range(num_blocks)]
    blocks = [[] for _ in range(num_blocks)]
    k = 0
    for i in range(max(data_lens)):
        for b in range(num_blocks):
            if i < data_lens[b]:
                blocks[b].append(codewords[k])
                k += 1
    for i in range(ecc_len):
        for b in range(num_blocks):
            blocks[b].append(codewords[k])
            k += 1
    assert k == total
    for b, block in enumerate(blocks):
        assert _syndromes_zero(block, ecc_len), f"Reed-Solomon check failed in block {b}"

    data_bits = "".join(f"{c:08b}" for b, block in enumerate(blocks) for c in block[:data_lens[b]])
    assert data_bits[:4] == "0100", "not byte mode"
    cc = 8 if version <= 9 else 16
    length = int(data_bits[4:4 + cc], 2)
    start = 4 + cc
    out = bytes(int(data_bits[start + 8 * i:start + 8 * i + 8], 2) for i in range(length))
    tail = data_bits[start + 8 * length:start + 8 * length + 4]
    assert set(tail) <= {"0"}, "missing terminator"
    return out


# ---------------------------------------------------------------------- #
# Tests
# ---------------------------------------------------------------------- #
SIZES = [0, 1, 2, 17, 32, 106, 200, 271, 512, 1000, 1500, 2048]


@pytest.mark.parametrize("ecl", "LMQH")
@pytest.mark.parametrize("n", SIZES)
def test_round_trip_through_independent_reader(ecl, n):
    data = random.Random(n * 7 + ord(ecl)).randbytes(n)
    try:
        code = qr.encode_bytes(data, ecl)
    except qr.QrTooLarge:
        assert n > 1200  # only large payloads at high ECC levels can overflow
        return
    assert decode_modules(code.modules) == data


@pytest.mark.parametrize("mask", range(8))
def test_every_mask_decodes(mask):
    data = b'{"v":1,"category":"help","text":"mask test"}'
    code = qr.encode_bytes(data, "M", mask=mask)
    assert code.mask == mask
    assert decode_modules(code.modules) == data


@pytest.mark.parametrize("version", [1, 2, 6, 7, 9, 10, 14, 21, 27, 33, 40])
def test_reader_is_validated_against_segno(version):
    segno = pytest.importorskip("segno")
    data = random.Random(version).randbytes(qr.num_data_codewords(version, "L") - 3)
    for ecl in "LMQH":
        cap = qr.num_data_codewords(version, ecl) - (2 if version <= 9 else 3)
        chunk = data[:cap]
        ref = segno.make_qr(chunk, error=ecl.lower(), mode="byte", version=version, boost_error=False)
        matrix = [[bool(v) for v in row] for row in ref.matrix]
        assert decode_modules(matrix) == chunk
        # Function patterns, format and version info match segno exactly.
        ours = qr.encode_bytes(chunk, ecl, mask=ref.mask, version=version)
        fn = _function_map(version)
        for y in range(len(matrix)):
            for x in range(len(matrix)):
                if fn[y][x]:
                    assert ours.modules[y][x] == matrix[y][x], (version, ecl, x, y)


def test_known_constants():
    assert qr.format_bits("M", 0) == 0x5412
    assert qr.format_bits("L", 0) == 0x77C4
    assert qr.format_bits("H", 7) == 0x083B
    assert qr.version_bits(7) == 0x07C94
    assert qr.version_bits(40) == 0x28C69
    assert qr.alignment_positions(1) == []
    assert qr.alignment_positions(2) == [6, 18]
    assert qr.alignment_positions(7) == [6, 22, 38]
    assert qr.alignment_positions(32) == [6, 34, 60, 86, 112, 138]
    assert qr.alignment_positions(36) == [6, 24, 50, 76, 102, 128, 154]
    assert qr.alignment_positions(40) == [6, 30, 58, 86, 114, 142, 170]
    assert qr.num_data_codewords(40, "L") == 2956
    assert qr.num_data_codewords(1, "H") == 9


def test_smallest_version_and_capacity_limit():
    assert qr.encode_bytes(b"x" * 14, "M").version == 1
    assert qr.encode_bytes(b"x" * 15, "M").version == 2
    assert qr.encode_bytes(b"x" * 2953, "L").version == 40
    with pytest.raises(qr.QrTooLarge):
        qr.encode_bytes(b"x" * 2954, "L")
    with pytest.raises(ValueError):
        qr.encode_bytes(b"x", "Z")


def test_auto_mask_picks_lowest_penalty():
    data = b"Going Dark mask selection"
    auto = qr.encode_bytes(data, "Q")
    penalties = [qr.encode_bytes(data, "Q", mask=m, version=auto.version).penalty_score() for m in range(8)]
    assert penalties[auto.mask] == min(penalties)


def test_largest_report_fits_and_svg_is_well_formed():
    from going_dark.report import MAX_ENCODED_BYTES

    svg = qr.payload_svg(b"\xe2\x9c\x9a" * (MAX_ENCODED_BYTES // 3), title='A <b>&</b> "t"')
    root = ET.fromstring(svg.split("\n", 1)[1])
    assert root.tag.endswith("svg")
    _, _, w, h = map(int, root.get("viewBox").split())
    assert w == h and (w - 8 - 17) % 4 == 0
    assert root.find("{http://www.w3.org/2000/svg}title").text == 'A <b>&</b> "t"'


def test_reader_detects_a_single_flipped_module():
    """Guards against a reader that would accept anything."""
    code = qr.encode_bytes(b"integrity check", "M", mask=3)
    fn = _function_map(code.version)
    x, y = next((x, y) for y in range(code.size) for x in range(code.size - 1, -1, -1) if not fn[y][x])
    damaged = [row[:] for row in code.modules]
    damaged[y][x] = not damaged[y][x]
    with pytest.raises(AssertionError):
        decode_modules(damaged)
