"""Integer-only FP32-bit-pattern to BF16 DRAIN payload conversion."""
from config_replay import uint


def fp32_to_bf16(bits):
    uint(bits, 32)
    sign = (bits >> 16) & 0x8000
    exponent = (bits >> 23) & 255
    fraction = bits & 0x7fffff
    if exponent == 255 and fraction:
        return sign | 0x7fc0
    upper, remainder = divmod(bits, 1 << 16)
    increment = remainder > 0x8000 or (remainder == 0x8000 and upper & 1)
    return (upper + int(increment)) & 0xffff


def drain_payload(word, known_mask, row, start, count):
    uint(word, 256); uint(known_mask, 256)
    if type(row) is not int or not 0 <= row < 10:
        raise ValueError('row outside Y bank slot')
    if type(start) is not int or type(count) is not int or start < 0 or count <= 0 or start+count > 80:
        raise ValueError('invalid DRAIN column interval')
    payload = 0
    for lane in range(8):
        if start <= row*8+lane < start+count:
            if (known_mask >> (32*lane)) & 0xffffffff != 0xffffffff:
                raise ValueError('unknown active DRAIN word')
            payload |= fp32_to_bf16((word >> (32*lane)) & 0xffffffff) << (16*lane)
    return payload
