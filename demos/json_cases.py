"""结构化输出的十种坏法，逐条跑给你看。

每条都写：输入长什么样 → 我们的检测器判定什么 → 为什么这条危险。
"""

from __future__ import annotations

import json
import sys

sys.path.insert(0, ".")

from pitfalls.json_guard import check_relation, check_types, parse


def row(no: str, title: str, text: str, expect_kind: str, danger: str,
        require_keys=None):
    r = parse(text, require_keys=require_keys)
    got = r.kind if r.ok else r.kind
    mark = "✓" if got == expect_kind else "✗"
    print(f"\n{mark} [{no}] {title}")
    print(f"    输入：{text[:64]!r}{'…' if len(text) > 64 else ''}")
    print(f"    判定：{got}｜ok={r.ok}")
    for n in r.notes:
        print(f"      · {n}")
    print(f"    危险：{danger}")
    return got == expect_kind


def main():
    ok = 0
    total = 0

    def t(*a, **kw):
        nonlocal ok, total
        total += 1
        if row(*a, **kw):
            ok += 1

    print("=" * 76)
    print("结构化输出的十种坏法")
    print("=" * 76)

    t("01", "正常 JSON", '{"total": 100}', "ok",
      "——这是唯一不需要处理的")

    t("02", "外面包了 ```json 围栏", '```json\n{"total": 100}\n```', "fenced",
      "很多解析器直接崩。注意：剥掉了也要记账，长期非零说明提示词没约束住")

    t("03", "尾部截断", '{"total": 100, "items": [1, 2', "truncated",
      "撞 max_tokens，接口不报错。末尾不是 } 或 ] 就是截断")

    t("04", "JSON 里写注释", '{"total": 100 // 这是总价\n}', "not_json",
      "标准 JSON 不认注释，模型觉得很自然")

    t("05", "中文引号混入", '{\u201ctotal\u201d: 100}', "not_json",
      "看起来像引号，是 U+201C。报错位置会指到奇怪的地方")

    t("06", "返回 null 而非对象", 'null', "null_top",
      "顶层不是对象。下游 .get() 会 AttributeError")

    t("07", "数字被写成字符串", '{"total": "100"}', "ok",
      "JSON 合法！必须靠类型校验，parse 拦不住")

    t("08", "缺必填字段但 JSON 合法", '{"items": []}', "ok",
      "最容易漏的一类：语法全对，语义缺失", require_keys=["total"])

    t("09", "一次输出两个 JSON", '{"draft": 1}\n{"final": 2}', "double_json",
      "只取第一个会拿到废弃的草稿版")

    t("10", "语义错：总价对不上", '{"total": 100, "subtotal": 50, "tax": 13}', "ok",
      "结构全对、类型全对，但 50+13≠100。只有业务规则能抓")

    print("\n" + "=" * 76)
    print("第 10 条单独验一下：结构校验完全无效，业务规则才抓得住")
    print("=" * 76)
    data = {"total": 100, "subtotal": 50, "tax": 13}
    print(f"  字段齐全：{set(data) == {'total','subtotal','tax'}}")
    print(f"  类型正确：{check_types(data, {'total': int, 'subtotal': int, 'tax': int}) == []}")
    print(f"  关系错了：{check_relation(data)}")

    print("\n" + "=" * 76)
    print("类型漂移：JSON 合法但语义错")
    print("=" * 76)
    bad = {"total": "100", "flag": True}
    probs = check_types(bad, {"total": int, "flag": int})
    for p in probs:
        print("  ·", p)

    print(f"\n{'=' * 76}")
    print(f"通过 {ok}/{total}")
    print("=" * 76)
    print("结论：json.loads 成功只代表「是合法 JSON」，")
    print("      上面十种里有一半能在语法正确的状态下出错。")


if __name__ == "__main__":
    main()
