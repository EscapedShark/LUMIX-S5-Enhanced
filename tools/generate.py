"""把功能目录变成 C。所有原厂值都在这里和镜像核对，不符就构建失败。"""
from __future__ import annotations

from pathlib import Path

import catalog
from catalog import stock as sym
from catalog.model import ANY, Action, Call, Half, Insert, Setting, T, Word, english

from . import base, layout, stock
from .thumb import encode_branch


class CatalogError(RuntimeError):
    pass


def ident(prefix: str, name: str) -> str:
    return prefix + name.replace(".", "_").upper()


def cstr(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def both(s: str) -> str:
    """C 里的一个 Words：中文，英文。"""
    return f"{{ {cstr(s)}, {cstr(english(s))} }}"


# ---- 核对 ------------------------------------------------------------------

def _span(item) -> tuple[int, int]:
    return item.at, 2 if isinstance(item, Half) else 4


def check() -> None:
    for name, at, sig, *_ in sym.FUNCTIONS:
        if stock.image()[at - stock.BASE:at - stock.BASE + 4].hex() != sig:
            raise CatalogError(f"原厂函数 {name} 在 {at:#x} 的开头字节不符")
    for at, to, link in sym.GUI_BRANCHES:
        if stock.u32(at) != encode_branch(at, to, link):
            raise CatalogError(f"界面依赖的分支 {at:#x} 与原厂不符")
    for at, word in sym.GUI_WORDS:
        if stock.u32(at) != word:
            raise CatalogError(f"界面依赖的常量 {at:#x} 与原厂不符")
    for at in [sym.GUI_RECV_SITE, *(it.at for g in catalog.GROUPS for it in g.items if isinstance(it, (Call, Insert)))]:
        if at % 8 == 6:
            raise CatalogError(f"{at:#x} 的 BL 跨在两个 8 字节之间，没法一次写完：关机停在中间会留下半条指令")

    taken: dict[int, str] = {}
    for at in base.HOOKS:
        taken[at] = taken[at + 2] = "底座"
    for at in base.HALFWORDS:
        taken[at] = "底座"
    for g in catalog.GROUPS:
        for it in g.items:
            at, size = _span(it)
            where = f"{g.name} 的 {at:#010x}"
            if at % 2 or not stock.inside(at, size):
                raise CatalogError(f"{where} 不在原厂镜像内")
            for lo, hi in sym.FORBIDDEN + (layout.OURS,):
                if at < hi and at + size > lo:
                    raise CatalogError(f"{where} 落在禁止区间")
            for h in range(at, at + size, 2):
                if h in taken:
                    raise CatalogError(f"{where} 与“{taken[h]}”重复")
                taken[h] = g.name
            if isinstance(it, Half):
                ok = stock.u16(at) == it.stock and it.value != it.stock
            elif isinstance(it, Call):
                ok = stock.u32(at) == encode_branch(at, it.to, it.link)
            else:
                ok = stock.u32(at) == it.stock
            if isinstance(it, Insert) and stock.u16(at) >> 11 < 0b11101:
                raise CatalogError(f"{where} 盖掉的是两条 2 字节的指令，别的核心可能正好停在中间")
            if not ok:
                raise CatalogError(f"{where} 的原厂值不符")

    names = {g.name for g in catalog.GROUPS}
    keys = [s.key for s in catalog.SETTINGS]
    if len(set(keys)) != len(keys) or len(names) != len(catalog.GROUPS):
        raise CatalogError("名称重复")
    if len(catalog.GROUPS) > 64:
        raise CatalogError("补丁组超过 64 个")
    used = set()
    for s in catalog.SETTINGS:
        if not 2 <= len(s.values) <= 100 or not 0 <= s.default < len(s.values):
            raise CatalogError(f"{s.key} 的取值有误")
        for want, groups in s.needs.items():
            if want != ANY and not 0 < want < min(31, len(s.values)):      # Want.values 只有 32 位，31 以后的共用最后一位
                raise CatalogError(f"{s.key} 引用了不存在的取值 {want}，或者它在第 30 个以后")
            used.update(groups)
    if used != names:
        raise CatalogError(f"补丁组未被引用或不存在：{sorted(used ^ names)}")
    for p in catalog.PAGES:
        for r in p.rows:
            if len(r.help) != 3 or not all(r.help):
                raise CatalogError(f"{r.label} 需要三段说明")
    for text in catalog.texts():
        if not isinstance(text, T) and any(0x3000 <= ord(c) for c in text):
            raise CatalogError(f"“{text}”没有写英文")


# ---- 输出 ------------------------------------------------------------------

def stock_header() -> str:
    out = ["#pragma once", "#include <stdint.h>", ""]
    for name, at, _, ret, args, note in sym.FUNCTIONS:
        out.append(f"/* {note or name} */" if note else "")
        out.append(f"#define stock_{name} (({ret} (*)({args}))(uintptr_t){at | 1:#010x}u)")
    out.append("")
    for name, at, typ, note in sym.VARIABLES:
        base_type, _, dims = typ.partition("[")
        ptr = f"volatile {base_type} (*)[{dims}" if dims else f"volatile {base_type} *"
        out.append(f"#define stock_{name} (*({ptr})(uintptr_t){at:#010x}u)" + (f" /* {note} */" if note else ""))
    out.append(f"#define STOCK_GUI_RECV_SITE {sym.GUI_RECV_SITE:#010x}u")
    out.append(f"#define STOCK_GUI_RECV {0x067EA67A:#010x}u")
    return "\n".join(out) + "\n"


def stock_checks() -> str:
    rows = "".join(f"    {{ {at:#010x}u, {encode_branch(at, to, link):#010x}u }},\n" for at, to, link in sym.GUI_BRANCHES)
    rows += "".join(f"    {{ {at:#010x}u, {w:#010x}u }},\n" for at, w in sym.GUI_WORDS)
    return f"const Known k_gui_code[] = {{\n{rows}}};\nconst uint32_t k_gui_code_count = COUNT(k_gui_code);\n"


def catalog_header() -> str:
    out = ["#pragma once", '#include "catalog_types.h"', ""]

    def enum(items, last):
        out.append("enum {\n" + "".join(f"    {i},\n" for i in items) + f"    {last}\n}};")

    enum([ident("S_", s.key) for s in catalog.SETTINGS], "SETTING_COUNT")
    enum([ident("G_", g.name) for g in catalog.GROUPS], "GROUP_COUNT")
    enum([ident("A_", a.name) for a in catalog.ACTIONS], "ACTION_COUNT")
    out.append(f"#define PAGE_COUNT {len(catalog.PAGES)}")
    out.append(f"#define IMPORT_COUNT {sum(s.old is not None for s in catalog.SETTINGS)}")
    out.append(f"#define RETIRED_COUNT {len(catalog.RETIRED)}")
    out += ["extern const SettingInfo k_settings[SETTING_COUNT];", "extern const PageInfo k_pages[PAGE_COUNT];",
            "extern const Group k_groups[GROUP_COUNT];", "extern const Want k_wants[];", "extern const uint32_t k_want_count;",
            "extern const OldField k_old_fields[IMPORT_COUNT];", "extern const char *const k_retired[RETIRED_COUNT];",
            "extern const Known k_gui_code[];", "extern const uint32_t k_gui_code_count;"]
    return "\n".join(out) + "\n"


def catalog_source() -> str:
    out = ['#include "defs.h"', '#include "catalog.h"', ""]
    symbols = sorted({it.hook for g in catalog.GROUPS for it in g.items if isinstance(it, (Call, Insert))})
    words = sorted({it.symbol for g in catalog.GROUPS for it in g.items if isinstance(it, Word)})
    out += [f"extern const char {x}[];" for x in symbols] + [f"extern uint32_t {x};" for x in words] + [""]

    for i, s in enumerate(catalog.SETTINGS):
        out.append(f"static const Words k_names_{i}[] = {{ {', '.join(both(v) for v in s.values)} }};")
    out.append("const SettingInfo k_settings[SETTING_COUNT] = {")
    for i, s in enumerate(catalog.SETTINGS):
        out.append(f"    [{ident('S_', s.key)}] = {{ {cstr(s.key)}, {both(s.label)}, k_names_{i}, {len(s.values)}, {s.default} }},")
    out.append("};\n")

    actions = {a.name: i for i, a in enumerate(catalog.ACTIONS)}
    for n, p in enumerate(catalog.PAGES):
        out.append(f"static const Row k_rows_{n}[] = {{")
        for r in p.rows:
            h = ", ".join(both(x) for x in r.help)
            if isinstance(r, Setting):
                out.append(f"    {{ ROW_SETTING, {ident('S_', r.key)}, {both(r.label)}, {both('')}, {{ {h} }} }},")
            else:
                assert isinstance(r, Action) and r.name in actions
                out.append(f"    {{ ROW_ACTION, {ident('A_', r.name)}, {both(r.label)}, {both(r.value)}, {{ {h} }} }},")
        out.append("};")
    out.append("const PageInfo k_pages[PAGE_COUNT] = {")
    out += [f"    {{ {both(p.title)}, k_rows_{n}, {len(p.rows)} }}," for n, p in enumerate(catalog.PAGES)]
    out.append("};\n")

    for g in catalog.GROUPS:
        halves = [it for it in g.items if isinstance(it, Half)]
        links = [it for it in g.items if not isinstance(it, Half)]
        if halves:
            out.append(f"static const Patch k_patch_{g.name}[] = {{")
            out += [f"    {{ {h.at:#010x}u, {h.stock:#06x}u, {h.value:#06x}u }}," for h in halves]
            out.append("};")
        if links:
            out.append(f"static const Link k_link_{g.name}[] = {{")
            for k in links:
                if isinstance(k, Call):
                    out.append(f"    {{ {k.at:#010x}u, {encode_branch(k.at, k.to, k.link):#010x}u, {k.hook}, {'LINK_CALL' if k.link else 'LINK_JUMP'} }},")
                elif isinstance(k, Insert):
                    out.append(f"    {{ {k.at:#010x}u, {k.stock:#010x}u, {k.hook}, LINK_CALL }},")
                else:
                    out.append(f"    {{ {k.at:#010x}u, {k.stock:#010x}u, &{k.symbol}, LINK_WORD }},")
            out.append("};")
    out.append("const Group k_groups[GROUP_COUNT] = {")
    for g in catalog.GROUPS:
        h = sum(isinstance(it, Half) for it in g.items)
        k = len(g.items) - h
        out.append(f"    [{ident('G_', g.name)}] = {{ {f'k_patch_{g.name}' if h else 0}, {f'k_link_{g.name}' if k else 0}, {h}, {k} }},")
    out.append("};\n")

    out.append("const Want k_wants[] = {")
    count = 0
    for s in catalog.SETTINGS:
        per: dict[str, int] = {}
        for want, groups in s.needs.items():
            mask = ((1 << min(32, len(s.values))) - 2) if want == ANY else 1 << want
            for g in groups:
                per[g] = per.get(g, 0) | mask
        for g, mask in per.items():
            out.append(f"    {{ {ident('S_', s.key)}, {ident('G_', g)}, {mask:#x}u }},")
            count += 1
    out.append(f"}};\nconst uint32_t k_want_count = {count}u;\n")

    out.append("const OldField k_old_fields[IMPORT_COUNT] = {")
    for s in catalog.SETTINGS:
        if s.old:
            new = 0
            for v in range(min(8, s.old.mask + 1)):
                new |= (s.old.values.get(v, v if v < len(s.values) else s.default) & 15) << (4 * v)
            out.append(f"    {{ {ident('S_', s.key)}, {s.old.offset:#04x}, {s.old.shift}, {s.old.mask:#04x}, {new:#010x}u }},")
    out.append("};\n")
    out.append(f"const char *const k_retired[RETIRED_COUNT] = {{ {', '.join(map(cstr, catalog.RETIRED))} }};\n")
    out.append(stock_checks())
    return "\n".join(out)


def write(out: Path) -> None:
    check()
    out.mkdir(parents=True, exist_ok=True)
    files = {"stock.h": stock_header(), "layout.h": "#pragma once\n" + layout.header(),
             "catalog.h": catalog_header(), "catalog.c": catalog_source()}
    for name, text in files.items():
        path = out / name
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
