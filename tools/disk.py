"""存储卡：card.py 只管步骤，跟系统打交道的几件事各系统一份，在 mac.py 和 windows.py 里。这里是三个文件共用的。

两边都有的：S5、CARD、SPACES、EJECT、SEEN、ROOM、WHERE、SET_ASIDE、BIN、TRASH、HOME、SET_UP 这几句话，BACKUP_ROOT，以及
encoding、volume、quote、look、mounted、busy、in_use、users、space、unmount、mount_again、read、eject、why、shown、opening、lock。
"""
from __future__ import annotations


class CardError(RuntimeError):
    pass


def some(names: list[str]) -> str:
    """最多写出三个名字。"""
    return "、".join(names[:3]) + (f" 等 {len(names)} 个文件" if len(names) > 3 else "")
