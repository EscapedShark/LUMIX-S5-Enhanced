"""功能目录的数据类型。整个项目里，每个功能只在目录里写一次。"""
from __future__ import annotations

from dataclasses import dataclass, field

ANY = "any"          # 设置的任何非零取值


# ---- 文字 --------------------------------------------------------------------
class T(str):
    """菜单里的一段文字。本身就是中文，en 是英文。型号、数字这类两种语言一样的，直接写字符串。"""
    en: str

    def __new__(cls, chinese: str, en: str):
        text = super().__new__(cls, chinese)
        text.en = en
        return text


def english(text: str) -> str:
    return text.en if isinstance(text, T) else text


OFF, ON = T("关", "Off"), T("开", "On")


# ---- 对原厂内存的改动 --------------------------------------------------------
@dataclass(frozen=True)
class Half:
    """把一个半字从原厂值改成新值。

    一段代码占几个半字就写几条。挨着写、又同在一个对齐的 8 字节里的，引擎一次写完；跨到下一块的只能分两次写，
    要写明中间那一刻为什么无害。"""
    at: int
    stock: int
    value: int
    note: str = ""


@dataclass(frozen=True)
class Call:
    """把一条 BL 改为调用我们的函数。to 是原厂目标。link=False：原来是 B.W（原厂的中转），照样换成 B.W，我们的函数直接返回到最初的调用者。"""
    at: int
    to: int
    hook: str
    link: bool = True


@dataclass(frozen=True)
class Insert:
    """在原厂代码中间插一条 BL，盖掉原来的一条 4 字节的指令，它做的事由我们的函数做。

    不能盖两条 2 字节的：别的核心可能正好停在两条中间，换掉以后会从半截开始执行。"""
    at: int
    stock: int
    hook: str


@dataclass(frozen=True)
class Word:
    """把一个指针字改为指向我们的数据。symbol 是 C 变量，里面存着要写入的地址；为 0 表示还不可用。"""
    at: int
    stock: int
    symbol: str


@dataclass(frozen=True)
class Group:
    """一起生效、一起撤销的一组改动。只要有一处和原厂对不上，整组都不写。"""
    name: str
    note: str
    items: tuple


# ---- 菜单 --------------------------------------------------------------------
@dataclass(frozen=True)
class Old:
    """旧配置文件 S5_CC.CFG（v6，128 字节）里的位置，只用于第一次导入。"""
    offset: int
    shift: int = 0
    mask: int = 0xFF
    values: dict = field(default_factory=dict)      # 旧取值 -> 新取值；没写的照搬


@dataclass(frozen=True)
class Setting:
    key: str                    # 设置文件里的名称
    label: str
    help: tuple                 # 三段说明
    values: tuple = (OFF, ON)
    default: int = 0
    needs: dict = field(default_factory=dict)       # 取值或 ANY -> 需要的 Group 名称
    old: Old | None = None


@dataclass(frozen=True)
class Action:
    name: str                   # 生成 A_<NAME>
    label: str
    value: str
    help: tuple


@dataclass(frozen=True)
class Page:
    title: str
    rows: tuple
