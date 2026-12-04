"""A pure function: the Adler-32 checksum of a byte string."""

# The largest prime below 2**16; both 16-bit halves of a checksum are reduced modulo it.
MODULUS = 65521


def checksum(data: bytes, start: int = 1) -> int:
    """Return the Adler-32 checksum of ``data``, continuing from the checksum ``start``.

    The result equals ``zlib.adler32(data, start)``. ``start`` must itself be an Adler-32 value:
    non-negative, with both 16-bit halves below ``MODULUS``.
    """
    low = start & 0xFFFF
    high = start >> 16
    if start < 0 or low >= MODULUS or high >= MODULUS:
        raise ValueError(f"start must be an Adler-32 value, got {start}")
    for byte in data:
        low = (low + byte) % MODULUS
        high = (high + low) % MODULUS
    return (high << 16) | low
