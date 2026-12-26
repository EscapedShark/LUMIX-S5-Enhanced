"""功能目录：菜单、帮助、设置文件、补丁和文档都由这里生成。"""
from . import burst, color, device, focus, monitor, system, video
from .color import LUTS, SERIES  # noqa: F401
from .model import Action, Setting, T, english  # noqa: F401

PAGES = (video.PAGE, color.PAGE, burst.PAGE, monitor.PAGE, system.PAGE, device.PAGE)
GROUPS = (*video.GROUPS, *focus.GROUPS, *color.GROUPS, *burst.GROUPS, *monitor.GROUPS, *system.GROUPS)
SETTINGS = tuple(r for p in PAGES for r in p.rows if isinstance(r, Setting))
ACTIONS = tuple(r for p in PAGES for r in p.rows if isinstance(r, Action))
# 以前有、后来拿掉的设置。旧的设置文件里还写着它们，读到时不算写错。
RETIRED = ("burst.photo6k", "video.true24", "video.alli", "video.full60", "video.wide48")


def texts():
    """目录里会在菜单上出现的每一段文字。"""
    yield from (name for name, _ in SERIES)
    for p in PAGES:
        yield p.title
        for r in p.rows:
            yield from (r.label, *r.help, *(r.values if isinstance(r, Setting) else (r.value,)))
