"""在相机模型里把菜单的每个画面截成 PNG，用来目视检查。"""
from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image


def _png(raw: bytes, w: int, h: int, to: Path):
    px = b"".join(bytes(((v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31)) for (v,) in struct.iter_unpack("<H", raw))
    Image.frombytes("RGB", (w, h), px).save(to)


def take(out: Path) -> list[Path]:
    import catalog
    from tests.camera import DOWN, INFO, NEXT, OK, RIGHT, SURFACE_H, SURFACE_W, VAR
    from tests.helpers import camera, row_of
    out.mkdir(parents=True, exist_ok=True)
    for old in (*out.glob("lcd-*.png"), *out.glob("evf*-*.png")):   # 页和行会变，旧的留着会看错
        old.unlink()
    made = []
    for name, evf, (w, h), language in (("lcd", False, (960, 640), 0), ("evf", True, (1024, 768), 0), ("lcd-英文", False, (960, 640), 1), ("evf-英文", True, (1024, 768), 1)):
        c = camera({"ui.language": language}, (lambda c: c.w32(VAR["display"], 2)) if evf else None).open_menu()

        def shot(what):
            made.append(out / f"{name}-{what}.png")
            _png(c.screen(w, h), w, h, made[-1])
        for n, page in enumerate(catalog.PAGES):
            shot(f"{n + 1}-{page.title}")
            c.key(DOWN), c.key(RIGHT)
            shot(f"{n + 1}-{page.title}-改动")
            for _ in range(len(page.rows) - 2):
                c.key(DOWN)
            shot(f"{n + 1}-{page.title}-末行")
            c.key(INFO)
            shot(f"{n + 1}-{page.title}-说明")
            c.key(INFO), c.key(NEXT)
        page, row = row_of("reset")
        for _ in range(page):
            c.key(NEXT)
        for _ in range(row):
            c.key(DOWN)
        c.key(OK)
        shot("确认")
        c.run(600), c.key(OK)                   # 出来半秒后才能确认
        shot("恢复之后")
    c = camera(prepare=lambda c: c.switch(2, 120)).open_menu()    # 每秒 120 帧的取景器排版一样，只是每两行并成一行，看一张就够
    made.append(out / f"evf120-1-{catalog.PAGES[0].title}.png")
    _png(c.finder(), SURFACE_W, SURFACE_H, made[-1])
    return made
