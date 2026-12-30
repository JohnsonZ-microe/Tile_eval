"""Native Rev4 CTX/CMD decoding; not register-write or slot timing prediction."""

ACT_WORDS = (0x3f800000, 0xff800000, 0x41200000, 0xc1200000,
             0x41200000, 0, 0, 0)


def uint(value, width):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << width:
        raise ValueError('port value must be an unsigned %s-bit integer' % width)
    return value


def decode_context(words, mode=0):
    if not isinstance(words, (tuple, list)) or len(words) != 16:
        raise ValueError('sixteen CTX words required')
    words = tuple(uint(word, 32) for word in words)
    uint(mode, 32)
    fmt = words[2] & 7
    if fmt > 5:
        raise ValueError('reserved weight format')
    if (words[0] != 5120 | (160 << 16) or words[1] != 36 | (2304 << 16) or
            words[3] & 65535 != 1 or words[2] & 0x180 or mode & 3 or
            ((words[2] >> 5) & 1) != int(fmt in (2, 3)) or
            ((words[2] >> 3) & 3) != (0, 0, 2, 1, 1, 3)[fmt] or
            words[8:] != ACT_WORDS):
        raise ValueError('unsupported native CTX configuration')
    return dict(fmt=fmt, bias=bool(words[2] & 64), sblk128=bool(words[2] & 32),
                ncols=(8, 4, 4, 4, 8, 2)[fmt])


def decode_command(payload, pass_id, contexts):
    uint(payload, 512)
    uint(pass_id, 8)
    if not isinstance(contexts, (tuple, list)) or len(contexts) != 2:
        raise ValueError('two raw CTX banks required')
    phase = payload & 3
    class_kind = (payload >> 9) & 3
    context_id = (payload >> 11) & 1
    tokens = (payload >> 43) & 7
    if phase > 1 or class_kind == 3 or not 1 <= tokens <= 4 or ((payload >> 12) & 255) or ((payload >> 20) & 3) != 3:
        raise ValueError('illegal native CMD descriptor')
    words, mode = contexts[context_id]
    context = decode_context(words, mode)
    return dict(context, phase=phase, **{'pass': pass_id}, context=context_id,
                base=(payload >> 22) & ((1 << 21)-1), tokens=tokens,
                token_mask=(1 << tokens)-1, visit_slot=(payload >> 2) & 127,
                class_kind=class_kind, ybank=(payload >> 46) & 1,
                hbank=(payload >> 47) & 1, step_begin=bool((payload >> 48) & 1),
                step_end=bool((payload >> 49) & 1), expert=(payload >> 50) & 65535,
                step_id=(payload >> 256) & 0xffffffff,
                y_slots=tuple((payload >> (96+40*lane)) & 63 for lane in range(4)),
                weights=tuple((payload >> (102+40*lane)) & 0xffffffff for lane in range(4)))
