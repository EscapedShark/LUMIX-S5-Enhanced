"""Thumb-2 的 BL / B.W 编解码。"""


def encode_branch(source: int, target: int, link: bool) -> int:
    """两个半字拼成的小端 32 位字：低 16 位是第一个半字。"""
    delta = (target & ~1) - ((source & ~1) + 4)
    if not -(1 << 24) <= delta < (1 << 24):
        raise ValueError(f"跳转超出范围：{source:#x} -> {target:#x}")
    u = delta & 0x1FFFFFF
    sign, i1, i2 = (u >> 24) & 1, (u >> 23) & 1, (u >> 22) & 1
    hw1 = 0xF000 | sign << 10 | (u >> 12) & 0x3FF
    hw2 = (0xD000 if link else 0x9000) | (i1 ^ 1 ^ sign) << 13 | (i2 ^ 1 ^ sign) << 11 | (u >> 1) & 0x7FF
    return hw1 | hw2 << 16


def decode_branch(source: int, word: int):
    """返回 (目标地址, 是否 BL)；不是 BL / B.W 时返回 None。"""
    hw1, hw2 = word & 0xFFFF, word >> 16
    if hw1 & 0xF800 != 0xF000 or hw2 & 0x9000 != 0x9000:
        return None
    sign = (hw1 >> 10) & 1
    i1, i2 = (hw2 >> 13) & 1 ^ sign ^ 1, (hw2 >> 11) & 1 ^ sign ^ 1
    offset = sign << 24 | i1 << 23 | i2 << 22 | (hw1 & 0x3FF) << 12 | (hw2 & 0x7FF) << 1
    return (source + 4 + offset - (sign << 25)) & 0xFFFFFFFF, bool(hw2 & 0x4000)
