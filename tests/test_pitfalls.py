"""故障检测与容量预估的行为测试。零依赖。"""

from __future__ import annotations

import sys
import unittest

sys.path.insert(0, ".")

from pitfalls.capacity import (Hardware, Workload, diagnose_kv,
                               diagnose_queue_depth, plan_capacity)
from pitfalls.json_guard import (check_relation, check_types, parse)


class TestJsonParse(unittest.TestCase):
    def test_plain_ok(self):
        r = parse('{"a": 1}')
        self.assertTrue(r.ok)
        self.assertEqual(r.data["a"], 1)

    def test_fenced(self):
        r = parse('```json\n{"a": 1}\n```')
        self.assertTrue(r.ok)
        self.assertEqual(r.kind, "fenced")
        self.assertTrue(any("围栏" in n for n in r.notes))

    def test_truncated(self):
        r = parse('{"a": 1, "b": [1, 2')
        self.assertFalse(r.ok)
        self.assertEqual(r.kind, "truncated")

    def test_null_is_not_truncated(self):
        """null 是合法 JSON，不能被判成截断——第一版踩过这个坑。"""
        r = parse("null")
        self.assertEqual(r.kind, "null_top")

    def test_bare_number_is_not_truncated(self):
        r = parse("123")
        self.assertNotEqual(r.kind, "truncated")

    def test_comment_not_json(self):
        r = parse('{"a": 1 // 注释\n}')
        self.assertFalse(r.ok)

    def test_cjk_quote_flagged(self):
        r = parse('{\u201ca\u201d: 1}')
        self.assertFalse(r.ok)
        self.assertTrue(any("中文引号" in n for n in r.notes))

    def test_double_json(self):
        r = parse('{"draft": 1}\n{"final": 2}')
        self.assertEqual(r.kind, "double_json")

    def test_missing_required(self):
        r = parse('{"items": []}', require_keys=["total"])
        self.assertFalse(r.ok)
        self.assertTrue(any("缺必填字段" in n for n in r.notes))

    def test_number_as_string_passes_parse(self):
        """这是重点：语法合法，parse 拦不住，只能靠类型校验。"""
        r = parse('{"total": "100"}')
        self.assertTrue(r.ok)
        probs = check_types(r.data, {"total": int})
        self.assertTrue(probs)

    def test_bool_is_not_int(self):
        probs = check_types({"n": True}, {"n": int})
        self.assertTrue(probs, "Python 里 bool 是 int 子类，必须显式排除")


class TestSemantic(unittest.TestCase):
    def test_relation_catches_what_schema_misses(self):
        data = {"total": 100, "subtotal": 50, "tax": 13}
        self.assertEqual(len(data), 3)                  # 字段齐
        self.assertEqual(check_types(
            data, {"total": int, "subtotal": int, "tax": int}), [])  # 类型对
        probs = check_relation(data)                    # 但关系错
        self.assertTrue(probs)

    def test_relation_ok(self):
        self.assertEqual(check_relation(
            {"total": 113, "subtotal": 100, "tax": 13}), [])


class TestCapacity(unittest.TestCase):
    def setUp(self):
        self.w = Workload(peak_rps=6, avg_input_tokens=800, avg_output_tokens=500)
        self.h = Hardware(vram_gib=24, weights_gib=14.9, overhead_gib=2.0,
                          kv_per_seq_gib=1.0, measured_tps_at_slo=2400)

    def test_peak_tokens(self):
        self.assertAlmostEqual(self.w.peak_output_tps, 3000)

    def test_concurrency_uses_littles_law(self):
        """并发 = 到达率 × 处理时长，不是直接用 rps。"""
        conc = self.w.peak_concurrency(2400)
        self.assertAlmostEqual(conc, 6 * 500 / 2400, places=4)

    def test_no_tps_returns_zero_concurrency(self):
        conc = self.w.peak_concurrency(0)
        self.assertEqual(conc, 0.0, "算不出来就返回 0，不许瞎猜")

    def test_kv_room_limits(self):
        p = plan_capacity(self.w, self.h)
        self.assertEqual(p.concurrent_per_replica, 7)

    def test_kv_insufficient_warns(self):
        h = Hardware(vram_gib=24, weights_gib=22.0, overhead_gib=2.0,
                     kv_per_seq_gib=1.0, measured_tps_at_slo=2400)
        p = plan_capacity(self.w, h)
        self.assertEqual(p.concurrent_per_replica, 0)
        self.assertTrue(any("显存不够" in w for w in p.warnings))

    def test_missing_tps_warns(self):
        h = Hardware(vram_gib=24, weights_gib=14.9, measured_tps_at_slo=0)
        p = plan_capacity(self.w, h)
        self.assertTrue(any("measured_tps_at_slo" in w for w in p.warnings))

    def test_peak_vs_average_differs(self):
        w_avg = Workload(peak_rps=6, avg_input_tokens=800, avg_output_tokens=500)
        w_peak = Workload(peak_rps=30, avg_input_tokens=800, avg_output_tokens=500)
        a = plan_capacity(w_avg, self.h)
        b = plan_capacity(w_peak, self.h)
        self.assertGreater(b.replicas_total, a.replicas_total)

    def test_spare_added(self):
        p = plan_capacity(self.w, self.h, spare_replicas=2)
        self.assertEqual(p.replicas_total,
                         max(p.replicas_by_concurrency, p.replicas_by_throughput) + 2)


class TestDiagnose(unittest.TestCase):
    def test_queue_growing(self):
        self.assertIn("持续增长", diagnose_queue_depth([2, 5, 9, 16, 28]))

    def test_queue_stable(self):
        self.assertIn("平稳", diagnose_queue_depth([2, 3, 2, 3, 2]))

    def test_kv_levels(self):
        self.assertIn("充裕", diagnose_kv(0.4))
        self.assertIn("打满", diagnose_kv(0.97))


if __name__ == "__main__":
    unittest.main(verbosity=2)
