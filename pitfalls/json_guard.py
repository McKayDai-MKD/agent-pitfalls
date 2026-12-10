"""结构化输出的十种坏法，以及每种怎么被抓到。零第三方依赖。

这个模块只做一件事：把「解析成功」和「结果正确」分开。

核心判断：
    JSON 解析成功，只证明它是合法 JSON。
    它可能：被截断、被包了围栏、字段缺失、类型漂移、语义错。
    这些没有一个是 json.loads 能发现的。

所以 parse() 返回的不是数据，是 ParseOutcome —— 带诊断信息的结果。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# 返回类型用简单字符串常量，不用 Enum —— 这是给读者看的诊断代码，
# 少一层抽象更容易对上「现象」那一栏。
OK = "ok"
TRUNCATED = "truncated"
FENCED = "fenced"
COMMENT = "comment"
CJK_QUOTE = "cjk_quote"
DOUBLE_JSON = "double_json"
NULL_TOP = "null_top"
NOT_JSON = "not_json"


@dataclass
class ParseOutcome:
    ok: bool
    data: Optional[Any]
    kind: str                       # OK / TRUNCATED / ...
    notes: List[str] = field(default_factory=list)
    raw_excerpt: str = ""           # 出错时的原文片段，排查全靠它

    def __bool__(self) -> bool:
        return self.ok


def _strip_fence(text: str) -> tuple[str, bool]:
    """剥掉 ```json ... ``` 围栏。返回 (内容, 是否剥过)。"""
    s = text.strip()
    m = re.match(r"^```(?:json)?\s*\n?([\s\S]*?)\n?```\s*$", s)
    if m:
        return m.group(1).strip(), True
    # 只有开头没结尾（被截断在围栏内）
    m2 = re.match(r"^```(?:json)?\s*\n?([\s\S]*)$", s)
    if m2:
        return m2.group(1).strip(), True
    return s, False


def _looks_truncated(s: str) -> bool:
    """末尾不是 } 或 ] 就认为截断。这是最便宜也最有效的检测。

    ★ 但要排除合法的标量：null / true / false / 数字 / 带引号的字符串。
      第一版没排除，把合法的 null 判成了截断——这就是「检测器自己有 bug」。
    """
    t = s.rstrip()
    if not t:
        return False
    if t[-1] in "}]":
        return False
    # 完整标量不算截断
    if t in ("null", "true", "false"):
        return False
    if re.fullmatch(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", t):
        return False
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        return False
    return True


def _has_cjk_quote(s: str) -> bool:
    """检测中文引号混进 JSON。它们看起来像引号，但 JSON 不认。"""
    return "\u201c" in s or "\u201d" in s or "\u3002" in s


def _count_json_objects(s: str) -> int:
    """粗数独立 JSON 对象个数（顶层）。用于发现"先给草稿再给正式"。"""
    depth, count, in_str, esc = 0, 0, False, False
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch in "{[":
            if depth == 0:
                count += 1
            depth += 1
        elif ch in "}]":
            depth = max(0, depth - 1)
    return count


def parse(text: str, require_keys: Optional[List[str]] = None) -> ParseOutcome:
    """解析模型返回的文本，并把所有可疑点记进 notes。

    require_keys: 必填字段。缺了算失败——因为"JSON 合法但字段缺失"
    是最难查的一类，必须在入口拦住。
    """
    notes: List[str] = []
    excerpt = text[:200].replace("\n", " ")

    if not text or not text.strip():
        return ParseOutcome(False, None, NOT_JSON, ["输入为空"], excerpt)

    body, was_fenced = _strip_fence(text)
    if was_fenced:
        notes.append("剥掉了 ``` 围栏（模型习惯加，解析器必须处理）")

    if _has_cjk_quote(body):
        notes.append("检测到中文引号或中文标点，JSON 不认，多半会解析失败")

    if _looks_truncated(body):
        return ParseOutcome(
            False, None, TRUNCATED,
            notes + [f"末尾是 {body.rstrip()[-1:]!r}，不是 }} 或 ] → 判定为截断"],
            excerpt)

    if _count_json_objects(body) > 1:
        # 直接判定，不往下走——取哪个都是猜
        return ParseOutcome(False, None, DOUBLE_JSON,
                            ["检测到多个顶层 JSON 对象，无法确定哪个是正式版"],
                            excerpt)

    try:
        # strict=False 允许字符串里有控制字符（模型常输出换行不转义）
        data = json.loads(body, strict=False)
    except json.JSONDecodeError as e:
        return ParseOutcome(
            False, None, NOT_JSON,
            notes + [f"JSON 解析失败于 行{e.lineno} 列{e.colno}：{e.msg}",
                     f"出错位置附近：{body[max(0, e.pos - 30):e.pos + 30]!r}"],
            excerpt)

    if data is None:
        return ParseOutcome(False, None, NULL_TOP,
                            notes + ["顶层是 null，不是对象——下游 .get() 会 AttributeError"],
                            excerpt)
    if not isinstance(data, dict):
        return ParseOutcome(False, None, NOT_JSON,
                            notes + [f"顶层是 {type(data).__name__}，不是对象"], excerpt)

    if require_keys:
        missing = [k for k in require_keys if k not in data]
        if missing:
            return ParseOutcome(
                False, None, OK,
                notes + [f"JSON 合法但缺必填字段：{missing}"], excerpt)

    kind = FENCED if was_fenced else OK
    return ParseOutcome(True, data, kind, notes, excerpt)


# ------------------------------------------------------------------ 语义校验
def check_relation(data: Dict[str, Any]) -> List[str]:
    """业务关系校验。结构校验完全管不到这一层。

    这是「字段全齐但语义错」的唯一防线。
    """
    problems = []
    if all(k in data for k in ("total", "subtotal", "tax")):
        expected = data["subtotal"] + data["tax"]
        if abs(data["total"] - expected) > 1e-6:
            problems.append(
                f"total={data['total']} 但 subtotal+tax={expected}，差 {data['total'] - expected}")
    return problems


def check_types(data: Dict[str, Any], schema: Dict[str, type]) -> List[str]:
    """类型校验。JSON 里 "123" 和 123 都是合法的，但语义完全不同。"""
    problems = []
    for k, want in schema.items():
        if k not in data:
            continue
        v = data[k]
        if want is int and isinstance(v, bool):
            problems.append(f"{k} 是 bool，期望 int（Python 里 bool 是 int 子类，容易漏）")
        elif not isinstance(v, want):
            problems.append(f"{k} 类型是 {type(v).__name__}，期望 {want.__name__}（值={v!r}）")
    return problems
