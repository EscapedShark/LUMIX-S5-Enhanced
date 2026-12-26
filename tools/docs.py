"""由功能目录生成 docs/features.md。"""
from __future__ import annotations

import catalog
from catalog.model import ANY, Setting


def _both(text: str) -> str:
    """中文名称，后面写上英文菜单里叫什么。"""
    en = catalog.english(text)
    return text if en == text else f"{text}（{en}）"


def features() -> str:
    out = ["# 功能清单", "", "本文件由 `./s5 docs` 从 `catalog/` 生成，不要手改。", "",
           f"共 {len(catalog.PAGES)} 页，{len(catalog.SETTINGS)} 项设置，{len(catalog.GROUPS)} 组改动。"]
    for p in catalog.PAGES:
        out += ["", f"## {_both(p.title)}"]
        for r in p.rows:
            out += ["", f"### {_both(r.label)}", "", *(f"- {h}" for h in r.help)]
            if isinstance(r, Setting):
                choices = catalog.color.CHOICES.items() if r.key == "color.lut" else enumerate(r.values)     # LUT 按菜单里的次序
                values = "、".join(f"{i} {v}" + ("（默认）" if i == r.default else "") for i, v in choices)
                out.append(f"- 设置文件：`{r.key}`，取值 {values}")
                for want, groups in r.needs.items():
                    out.append(f"- 改动（{'开启时' if want == ANY else r.values[want]}）：" + "、".join(f"`{g}`" for g in groups))
    out += ["", "## 改动组", "", "| 组 | 作用 | 处数 | 第一处地址 |", "|---|---|---:|---|"]
    out += [f"| `{g.name}` | {g.note} | {len(g.items)} | `{min(i.at for i in g.items):#010x}` |" for g in catalog.GROUPS]
    return "\n".join(out) + "\n"
