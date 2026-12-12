"""Dependency-free QR Code (model 2) encoder, byte mode only, rendered as SVG.

Used for the QR fallback: a report's compact JSON wire format is encoded in a
QR code that another device can scan without any network at all.

The algorithm follows ISO/IEC 18004 and is structured after Project Nayuki's
public-domain-style reference implementation (MIT licence). Only what Going
Dark needs is implemented: byte mode, error-correction levels L/M/Q/H,
versions 1-40, automatic or fixed mask.

Verification status: tests/test_qr.py decodes every generated symbol with a
separately written reader (format BCH, unmasking, placement, de-interleaving,
Reed-Solomon syndromes, byte-mode parsing). When the optional ``segno`` package
is installed, that reader is checked against segno-generated symbols, and the
function patterns are compared module for module. Pad codewords differ from
segno's by design: segno adds an extra 0x00 after the terminator. Scanning
with physical phone cameras has not been verified yet.
"""

from __future__ import annotations

import re

# Error-correction level -> (index into tables, 2-bit format value)
ECC_LEVELS = {"L": (0, 1), "M": (1, 0), "Q": (2, 3), "H": (3, 2)}

_ECC_CODEWORDS_PER_BLOCK = (
    (-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),  # noqa: E501
    (-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28),  # noqa: E501
    (-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),  # noqa: E501
    (-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),  # noqa: E501
)
_NUM_ERROR_CORRECTION_BLOCKS = (
    (-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25),  # noqa: E501
    (-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49),  # noqa: E501
    (-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68),  # noqa: E501
    (-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81),  # noqa: E501
)

MIN_VERSION, MAX_VERSION = 1, 40


class QrTooLarge(ValueError):
    """The data does not fit in a version-40 QR code at the requested level."""


class QrCode:
    """An immutable QR symbol. ``modules[y][x]`` is True for a dark module."""

    def __init__(self, version: int, ecl: str, data_codewords: list[int], mask: int | None):
        self.version = version
        self.ecl = ecl
        self.size = version * 4 + 17
        n = self.size
        self.modules = [[False] * n for _ in range(n)]
        self._function = [[False] * n for _ in range(n)]

        self._draw_function_patterns()
        self._draw_codewords(self._add_ecc_and_interleave(data_codewords))

        if mask is None:
            best_penalty = None
            for m in range(8):
                self._apply_mask(m)
                self._draw_format_bits(m)
                penalty = self.penalty_score()
                if best_penalty is None or penalty < best_penalty:
                    mask, best_penalty = m, penalty
                self._apply_mask(m)  # XOR again to undo
        if not 0 <= mask <= 7:
            raise ValueError("mask must be 0-7")
        self.mask = mask
        self._apply_mask(mask)
        self._draw_format_bits(mask)
        del self._function

    # ------------------------------------------------------------------ #
    # Function patterns
    # ------------------------------------------------------------------ #
    def _set_function(self, x: int, y: int, dark: bool) -> None:
        self.modules[y][x] = dark
        self._function[y][x] = True

    def _draw_function_patterns(self) -> None:
        n = self.size
        for i in range(n):  # timing patterns
            self._set_function(6, i, i % 2 == 0)
            self._set_function(i, 6, i % 2 == 0)
        self._draw_finder(3, 3)
        self._draw_finder(n - 4, 3)
        self._draw_finder(3, n - 4)
        positions = alignment_positions(self.version)
        last = len(positions) - 1
        for i, px in enumerate(positions):
            for j, py in enumerate(positions):
                if (i == 0 and j == 0) or (i == 0 and j == last) or (i == last and j == 0):
                    continue  # these overlap finder patterns
                self._draw_alignment(px, py)
        self._draw_format_bits(0)  # placeholder; reserves the area
        self._draw_version()

    def _draw_finder(self, x: int, y: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                xx, yy = x + dx, y + dy
                if 0 <= xx < self.size and 0 <= yy < self.size:
                    dist = max(abs(dx), abs(dy))
                    self._set_function(xx, yy, dist not in (2, 4))

    def _draw_alignment(self, x: int, y: int) -> None:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self._set_function(x + dx, y + dy, max(abs(dx), abs(dy)) != 1)

    def _draw_format_bits(self, mask: int) -> None:
        bits = format_bits(self.ecl, mask)
        n = self.size
        for i in range(0, 6):
            self._set_function(8, i, _bit(bits, i))
        self._set_function(8, 7, _bit(bits, 6))
        self._set_function(8, 8, _bit(bits, 7))
        self._set_function(7, 8, _bit(bits, 8))
        for i in range(9, 15):
            self._set_function(14 - i, 8, _bit(bits, i))
        for i in range(0, 8):
            self._set_function(n - 1 - i, 8, _bit(bits, i))
        for i in range(8, 15):
            self._set_function(8, n - 15 + i, _bit(bits, i))
        self._set_function(8, n - 8, True)  # the "dark module"

    def _draw_version(self) -> None:
        if self.version < 7:
            return
        bits = version_bits(self.version)
        for i in range(18):
            dark = _bit(bits, i)
            a = self.size - 11 + i % 3
            b = i // 3
            self._set_function(a, b, dark)
            self._set_function(b, a, dark)

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    def _add_ecc_and_interleave(self, data: list[int]) -> list[int]:
        ver, idx = self.version, ECC_LEVELS[self.ecl][0]
        num_blocks = _NUM_ERROR_CORRECTION_BLOCKS[idx][ver]
        block_ecc_len = _ECC_CODEWORDS_PER_BLOCK[idx][ver]
        raw_codewords = num_raw_data_modules(ver) // 8
        if len(data) != raw_codewords - num_blocks * block_ecc_len:
            raise ValueError("wrong number of data codewords")
        num_short_blocks = num_blocks - raw_codewords % num_blocks
        short_block_len = raw_codewords // num_blocks

        divisor = rs_divisor(block_ecc_len)
        blocks = []
        k = 0
        for i in range(num_blocks):
            length = short_block_len - block_ecc_len + (0 if i < num_short_blocks else 1)
            dat = list(data[k:k + length])
            k += length
            ecc = rs_remainder(dat, divisor)
            if i < num_short_blocks:
                dat.append(0)  # padding, skipped during interleave
            blocks.append(dat + ecc)

        result = []
        for i in range(len(blocks[0])):
            for j, block in enumerate(blocks):
                if i != short_block_len - block_ecc_len or j >= num_short_blocks:
                    result.append(block[i])
        return result

    def _draw_codewords(self, data: list[int]) -> None:
        n = self.size
        total_bits = len(data) * 8
        i = 0
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5  # skip the vertical timing column
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = (n - 1 - vert) if upward else vert
                    if not self._function[y][x] and i < total_bits:
                        self.modules[y][x] = _bit(data[i >> 3], 7 - (i & 7))
                        i += 1
            right -= 2

    def _apply_mask(self, mask: int) -> None:
        fn = _MASKS[mask]
        for y in range(self.size):
            row, frow = self.modules[y], self._function[y]
            for x in range(self.size):
                if not frow[x] and fn(x, y):
                    row[x] = not row[x]

    # ------------------------------------------------------------------ #
    def penalty_score(self) -> int:
        """ISO 18004 mask penalty (rules N1-N4), used to choose a mask."""
        n = self.size
        rows = ["".join("1" if m else "0" for m in row) for row in self.modules]
        cols = ["".join(rows[y][x] for y in range(n)) for x in range(n)]
        penalty = 0
        for line in rows + cols:
            for run in _RUN_RE.finditer(line):
                penalty += 3 + (len(run.group()) - 5)
            penalty += 40 * (len(_FINDER_A.findall(line)) + len(_FINDER_B.findall(line)))
        for y in range(n - 1):
            r0, r1 = self.modules[y], self.modules[y + 1]
            for x in range(n - 1):
                c = r0[x]
                if c == r0[x + 1] == r1[x] == r1[x + 1]:
                    penalty += 3
        dark = sum(row.count("1") for row in rows)
        total = n * n
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        penalty += max(k, 0) * 10
        return penalty

    def to_svg(self, *, border: int = 4, module_px: int = 8, title: str = "QR code") -> str:
        """Render as a standalone SVG (black on white, ``border`` quiet modules)."""
        dim = self.size + 2 * border
        parts = []
        for y, row in enumerate(self.modules):
            for x, dark in enumerate(row):
                if dark:
                    parts.append(f"M{x + border},{y + border}h1v1h-1z")
        title_esc = (title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        px = dim * module_px
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" viewBox="0 0 {dim} {dim}"'
            f' width="{px}" height="{px}" shape-rendering="crispEdges" role="img">'
            f"<title>{title_esc}</title>"
            f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>'
            f'<path d="{"".join(parts)}" fill="#000000"/>'
            "</svg>\n"
        )


_RUN_RE = re.compile(r"0{5,}|1{5,}")
_FINDER_A = re.compile(r"(?=10111010000)")
_FINDER_B = re.compile(r"(?=00001011101)")

_MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


# ---------------------------------------------------------------------- #
# Public helpers
# ---------------------------------------------------------------------- #
def encode_bytes(data: bytes, ecl: str = "M", *, mask: int | None = None,
                 version: int | None = None) -> QrCode:
    """Encode ``data`` in byte mode using the smallest version that fits."""
    if ecl not in ECC_LEVELS:
        raise ValueError(f"error-correction level must be one of {sorted(ECC_LEVELS)}")
    data = bytes(data)
    versions = range(MIN_VERSION, MAX_VERSION + 1) if version is None else [version]
    for ver in versions:
        capacity_bits = num_data_codewords(ver, ecl) * 8
        cc_bits = 8 if ver <= 9 else 16
        if len(data) >= (1 << cc_bits):
            continue
        used = 4 + cc_bits + 8 * len(data)
        if used <= capacity_bits:
            break
    else:
        raise QrTooLarge(f"{len(data)} bytes do not fit in a QR code at level {ecl}")

    bits: list[int] = []
    _append_bits(bits, 0b0100, 4)  # byte mode indicator
    _append_bits(bits, len(data), cc_bits)
    for b in data:
        _append_bits(bits, b, 8)
    _append_bits(bits, 0, min(4, capacity_bits - len(bits)))  # terminator
    _append_bits(bits, 0, -len(bits) % 8)
    pad = 0xEC
    while len(bits) < capacity_bits:
        _append_bits(bits, pad, 8)
        pad ^= 0xEC ^ 0x11
    codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    return QrCode(ver, ecl, codewords, mask)


def payload_svg(data: bytes, *, title: str = "QR code") -> str:
    """SVG QR for ``data``: level M when it fits, else L (still scannable, larger)."""
    try:
        code = encode_bytes(data, "M")
    except QrTooLarge:
        code = encode_bytes(data, "L")
    return code.to_svg(title=title)


def num_raw_data_modules(ver: int) -> int:
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        num_align = ver // 7 + 2
        result -= (25 * num_align - 10) * num_align - 55
        if ver >= 7:
            result -= 36
    return result


def num_data_codewords(ver: int, ecl: str) -> int:
    idx = ECC_LEVELS[ecl][0]
    return (num_raw_data_modules(ver) // 8
            - _ECC_CODEWORDS_PER_BLOCK[idx][ver] * _NUM_ERROR_CORRECTION_BLOCKS[idx][ver])


def alignment_positions(ver: int) -> list[int]:
    if ver == 1:
        return []
    num_align = ver // 7 + 2
    step = (ver * 8 + num_align * 3 + 5) // (num_align * 4 - 4) * 2
    size = ver * 4 + 17
    result = [size - 7 - i * step for i in range(num_align - 1)] + [6]
    return list(reversed(result))


def format_bits(ecl: str, mask: int) -> int:
    """15-bit format information (BCH-protected, XOR-masked with 0x5412)."""
    data = ECC_LEVELS[ecl][1] << 3 | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (data << 10 | rem) ^ 0x5412


def version_bits(ver: int) -> int:
    rem = ver
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return ver << 12 | rem


def rs_multiply(x: int, y: int) -> int:
    """Multiply in GF(2^8) modulo x^8 + x^4 + x^3 + x^2 + 1."""
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def rs_divisor(degree: int) -> list[int]:
    """Generator polynomial coefficients, highest power first, leading 1 omitted."""
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = rs_multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = rs_multiply(root, 0x02)
    return result


def rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= rs_multiply(coef, factor)
    return result


def _append_bits(bits: list[int], value: int, length: int) -> None:
    for i in reversed(range(length)):
        bits.append((value >> i) & 1)


def _bit(value: int, i: int) -> bool:
    return ((value >> i) & 1) != 0
