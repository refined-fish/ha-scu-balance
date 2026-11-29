"""Pure-Python standard-library SM3 and SM2 (04||C1||C2||C3) implementation."""

from __future__ import annotations

import base64
import secrets

# GB/T 32918.5-2017 sm2p256v1 curve parameters
SM2_P = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFF
SM2_A = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFC
SM2_B = 0x28E9FA9E9D9F5E344D5A9E4BCF6509A7F39789F515AB8F92DDBCBD414D940E93
SM2_N = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFF7203DF6B21C6052B53BBF40939D54123
SM2_GX = 0x32C4AE2C1F1981195F9904466A39C9948FE30BBFF2660BE1715A4589334C74C7
SM2_GY = 0xBC3736A2F4F6779C59BDCEE36B692153D0A9877CC62A474002DF32E52139F0A0

_SM3_IV = (
    0x7380166F,
    0x4914B2B9,
    0x172442D7,
    0xDA8A0600,
    0xA96F30BC,
    0x163138AA,
    0xE38DEE4D,
    0xB0FB0E4E,
)

_MASK32 = 0xFFFFFFFF


def _rotl32(value: int, bits: int) -> int:
    bits %= 32
    if bits == 0:
        return value & _MASK32
    return ((value << bits) | (value >> (32 - bits))) & _MASK32


def _p0(x: int) -> int:
    return x ^ _rotl32(x, 9) ^ _rotl32(x, 17)


def _p1(x: int) -> int:
    return x ^ _rotl32(x, 15) ^ _rotl32(x, 23)


def _ff(x: int, y: int, z: int, j: int) -> int:
    if j < 16:
        return x ^ y ^ z
    return (x & y) | (x & z) | (y & z)


def _gg(x: int, y: int, z: int, j: int) -> int:
    if j < 16:
        return x ^ y ^ z
    return (x & y) | ((~x & _MASK32) & z)


def sm3_hash(data: bytes) -> bytes:
    """Compute GB/T 32905-2016 SM3 digest."""
    bit_len = len(data) * 8
    padded = bytearray(data)
    padded.append(0x80)
    while len(padded) % 64 != 56:
        padded.append(0x00)
    padded.extend(bit_len.to_bytes(8, "big"))

    v = list(_SM3_IV)
    for offset in range(0, len(padded), 64):
        block = padded[offset : offset + 64]
        w = [int.from_bytes(block[i : i + 4], "big") for i in range(0, 64, 4)]
        for j in range(16, 68):
            w.append(
                _p1(w[j - 16] ^ w[j - 9] ^ _rotl32(w[j - 3], 15))
                ^ _rotl32(w[j - 13], 7)
                ^ w[j - 6]
            )
        w1 = [w[j] ^ w[j + 4] for j in range(64)]

        a, b, c, d, e, f, g, h = v
        for j in range(64):
            t_j = 0x79CC4519 if j < 16 else 0x7A879D8A
            ss1 = _rotl32((_rotl32(a, 12) + e + _rotl32(t_j, j)) & _MASK32, 7)
            ss2 = ss1 ^ _rotl32(a, 12)
            tt1 = (_ff(a, b, c, j) + d + ss2 + w1[j]) & _MASK32
            tt2 = (_gg(e, f, g, j) + h + ss1 + w[j]) & _MASK32
            d = c
            c = _rotl32(b, 9)
            b = a
            a = tt1
            h = g
            g = _rotl32(f, 19)
            f = e
            e = _p0(tt2)

        for idx, reg in enumerate((a, b, c, d, e, f, g, h)):
            v[idx] ^= reg

    return b"".join(word.to_bytes(4, "big") for word in v)


def _kdf(z: bytes, key_len: int) -> bytes:
    """SM2 key derivation function based on SM3."""
    if key_len == 0:
        return b""
    out = bytearray()
    counter = 1
    while len(out) < key_len:
        out.extend(sm3_hash(z + counter.to_bytes(4, "big")))
        counter += 1
    return bytes(out[:key_len])


def is_on_sm2_curve(x: int, y: int) -> bool:
    """Verify that affine point (x, y) lies on sm2p256v1."""
    if not (0 <= x < SM2_P and 0 <= y < SM2_P) or (x == 0 and y == 0):
        return False
    lhs = (y * y) % SM2_P
    rhs = (x * x * x + SM2_A * x + SM2_B) % SM2_P
    return lhs == rhs


def _jacobian_double(pt: tuple[int, int, int]) -> tuple[int, int, int]:
    x1, y1, z1 = pt
    if z1 == 0 or y1 == 0:
        return (0, 1, 0)
    ysq = (y1 * y1) % SM2_P
    s = (4 * x1 * ysq) % SM2_P
    z1_sq = (z1 * z1) % SM2_P
    m = (3 * x1 * x1 + SM2_A * z1_sq * z1_sq) % SM2_P
    x3 = (m * m - 2 * s) % SM2_P
    y3 = (m * (s - x3) - 8 * ysq * ysq) % SM2_P
    z3 = (2 * y1 * z1) % SM2_P
    return (x3, y3, z3)


def _jacobian_add(
    p1: tuple[int, int, int], p2: tuple[int, int, int]
) -> tuple[int, int, int]:
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    if z1 == 0:
        return p2
    if z2 == 0:
        return p1

    z1z1 = (z1 * z1) % SM2_P
    z2z2 = (z2 * z2) % SM2_P
    u1 = (x1 * z2z2) % SM2_P
    u2 = (x2 * z1z1) % SM2_P
    s1 = (y1 * z2 * z2z2) % SM2_P
    s2 = (y2 * z1 * z1z1) % SM2_P

    if u1 == u2:
        if s1 != s2:
            return (0, 1, 0)
        return _jacobian_double(p1)

    h = (u2 - u1) % SM2_P
    r = (s2 - s1) % SM2_P
    hh = (h * h) % SM2_P
    hhh = (h * hh) % SM2_P
    v = (u1 * hh) % SM2_P
    x3 = (r * r - hhh - 2 * v) % SM2_P
    y3 = (r * (v - x3) - s1 * hhh) % SM2_P
    z3 = (h * z1 * z2) % SM2_P
    return (x3, y3, z3)


def _to_affine(pt: tuple[int, int, int]) -> tuple[int, int]:
    x, y, z = pt
    if z == 0:
        raise ValueError("SM2 point at infinity")
    z_inv = pow(z, -1, SM2_P)
    z_inv2 = (z_inv * z_inv) % SM2_P
    return ((x * z_inv2) % SM2_P, (y * z_inv2 * z_inv) % SM2_P)


def scalar_mult(k: int, point: tuple[int, int]) -> tuple[int, int]:
    """Multiply affine point by scalar k on sm2p256v1."""
    k %= SM2_N
    if k == 0:
        raise ValueError("SM2 scalar must be non-zero")
    acc = (0, 1, 0)
    addend = (point[0], point[1], 1)
    while k:
        if k & 1:
            acc = _jacobian_add(acc, addend)
        addend = _jacobian_double(addend)
        k >>= 1
    return _to_affine(acc)


def parse_uncompressed_pubkey(public_key_b64: str) -> tuple[int, int]:
    """Decode base64 SM2 public key (64-byte XY or 65-byte 04||XY)."""
    try:
        pub_bytes = base64.b64decode(public_key_b64.strip(), validate=True)
    except Exception as exc:
        raise ValueError(f"SM2 公钥 Base64 解码失败: {exc}") from exc

    if len(pub_bytes) == 65 and pub_bytes[0] == 0x04:
        pub_bytes = pub_bytes[1:]
    if len(pub_bytes) != 64:
        raise ValueError(f"SM2 公钥长度异常: {len(pub_bytes)}")

    px = int.from_bytes(pub_bytes[:32], "big")
    py = int.from_bytes(pub_bytes[32:], "big")
    if not is_on_sm2_curve(px, py):
        raise ValueError("SM2 公钥点不在 sm2p256v1 曲线上")
    return px, py


def sm2_encrypt_base64(plaintext: str, public_key_b64: str) -> str:
    """Encrypt plaintext with SM2 public key and return base64(04||C1||C2||C3)."""
    px, py = parse_uncompressed_pubkey(public_key_b64)
    msg = plaintext.encode("utf-8")

    while True:
        k = secrets.randbelow(SM2_N - 1) + 1
        x1, y1 = scalar_mult(k, (SM2_GX, SM2_GY))
        c1 = b"\x04" + x1.to_bytes(32, "big") + y1.to_bytes(32, "big")

        x2, y2 = scalar_mult(k, (px, py))
        x2_b = x2.to_bytes(32, "big")
        y2_b = y2.to_bytes(32, "big")

        t = _kdf(x2_b + y2_b, len(msg))
        if msg and not any(t):
            continue

        c2 = bytes(m ^ mask for m, mask in zip(msg, t))
        c3 = sm3_hash(x2_b + msg + y2_b)
        return base64.b64encode(c1 + c2 + c3).decode("ascii")
