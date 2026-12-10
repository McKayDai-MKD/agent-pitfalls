"""容量预估与并发诊断，用真实量级跑一遍。

默认参数取自公开的典型配置（8B 模型 / BF16 / 24GiB 卡），
换成你自己的数才有意义。
"""

from __future__ import annotations

import sys

sys.path.insert(0, ".")

from pitfalls.capacity import (Hardware, Workload, diagnose_kv,
                               diagnose_queue_depth, plan_capacity,
                               why_gpu_util_alone_is_wrong)


def show(title: str, plan) -> None:
    print(f"\n{'=' * 74}\n{title}\n{'=' * 74}")
    print(plan.report())


def main():
    print("容量预估 · 三个陷阱逐个演示")
    print("=" * 74)

    # ---------------------------------------------------------- 基准
    w = Workload(peak_rps=6, avg_input_tokens=800, avg_output_tokens=500)
    h = Hardware(vram_gib=24, weights_gib=14.9, overhead_gib=2.0,
                 kv_per_seq_gib=1.0, measured_tps_at_slo=2400, gpu_hour_price=3.0)
    print(f"\n流量：峰值 {w.peak_rps} 请求/秒 × {w.avg_output_tokens} 输出 token "
          f"= {w.peak_output_tps:.0f} 输出 token/秒")
    p = plan_capacity(w, h)
    show("基准：填对了所有参数", p)

    # ---------------------------------------------------------- 陷阱1
    h2 = Hardware(vram_gib=24, weights_gib=14.9, overhead_gib=2.0,
                  kv_per_seq_gib=1.0, measured_tps_at_slo=0)   # 没填
    show("陷阱 1｜吞吐没在目标延迟下测 → 拒绝给可信数字",
         plan_capacity(w, h2))

    # ---------------------------------------------------------- 陷阱2
    h3 = Hardware(vram_gib=24, weights_gib=22.0, overhead_gib=2.0,
                  kv_per_seq_gib=1.0, measured_tps_at_slo=2400)
    show("陷阱 2｜只算权重忘算 KV cache → 显存根本不够", plan_capacity(w, h3))

    # ---------------------------------------------------------- 陷阱3
    w_peak = Workload(peak_rps=30, avg_input_tokens=800, avg_output_tokens=500)
    p_avg = plan_capacity(Workload(peak_rps=6, avg_input_tokens=800,
                                   avg_output_tokens=500), h)
    p_pk = plan_capacity(w_peak, h)
    show("陷阱 3｜用平均流量（6 rps）", p_avg)
    show("       同一套硬件，用峰值流量（30 rps）", p_pk)
    print(f"\n  差 {p_pk.replicas_total - p_avg.replicas_total} 个副本 —— "
          f"按平均值规划，大促当天必崩")

    # ---------------------------------------------------------- 并发诊断
    print(f"\n{'=' * 74}\n并发诊断：队列深度与 KV cache\n{'=' * 74}")
    for label, depths in [
        ("平稳", [2, 3, 2, 3, 2]),
        ("持续增长（过载）", [2, 5, 9, 16, 28]),
        ("长期偏高", [12, 14, 13, 15, 12]),
    ]:
        print(f"  队列 {label:<12} → {diagnose_queue_depth(depths)}")

    print()
    for u in (0.4, 0.72, 0.88, 0.97):
        print(f"  KV 使用率 {u:.0%} → {diagnose_kv(u)}")

    print(f"\n{'=' * 74}\n为什么不能只看 GPU 利用率扩缩容\n{'=' * 74}")
    cases = [
        ("满载但健康", 0.95, 1.0, 0.40),
        ("真过载", 0.95, 20.0, 0.92),
        ("瓶颈不在 GPU", 0.35, 20.0, 0.50),
    ]
    for label, util, queue, kv in cases:
        print(f"  {label:<14} util={util:.0%} queue={queue:.0f} kv={kv:.0%}")
        print(f"    → {why_gpu_util_alone_is_wrong(util, queue, kv)}")

    print(f"\n{'=' * 74}")
    print("结论")
    print("=" * 74)
    print("  容量按 token 算，不按请求数；用峰值，不用平均")
    print("  吞吐要用目标延迟下的实测值，峰值吞吐会低估一倍以上")
    print("  忘算 KV cache 是最常见的错误——模型没变，并发一变就装不下")
    print("  扩缩容看队列深度 + KV cache，别只看 GPU 利用率")


if __name__ == "__main__":
    main()
