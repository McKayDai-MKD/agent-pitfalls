"""容量预估与并发诊断。零依赖。

这一块最容易算错，因为它看起来像简单乘除法，实际有三个陷阱：
  1. 用平均流量而不是峰值
  2. 用峰值吞吐而不是「目标延迟下的吞吐」
  3. 忘算 KV cache —— 只算了模型权重

公式本身不难，难的是输入。所以这个模块的重点是：
把「你填错了什么」明确报出来，而不是算出个漂亮数字让你放心。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional


@dataclass
class Workload:
    """真实流量画像。这些数字必须来自实测或日志，不能猜。"""
    peak_rps: float               # 峰值请求/秒
    avg_input_tokens: int         # 平均输入 token
    avg_output_tokens: int        # 平均输出 token
    avg_latency_s: float = 0.0    # ★ 单请求平均处理时长（秒）

    def peak_concurrency(self, tps_per_replica: float) -> float:
        """峰值同时在跑的请求数。

        ★ 这里是最容易搞错的一步：rps 不等于并发。
        用利特尔法则：并发 = 到达率 × 处理时长。
        第一版直接用 rps 当并发数，算出「2 个副本就够」——
        而实际单副本只装得下 7 个并发，明显矛盾。
        """
        if self.avg_latency_s > 0:
            return self.peak_rps * self.avg_latency_s
        # 没给时长就用 token 反推：时长 ≈ 输出 token / 单副本 tps
        if tps_per_replica > 0:
            return self.peak_rps * (self.avg_output_tokens / tps_per_replica)
        # 两个都没有 → 无法换算，返回 0 让上层报错，不要瞎猜
        return 0.0

    @property
    def peak_output_tps(self) -> float:
        """峰值输出 token/秒。容量规划按这个算，不按请求数。"""
        return self.peak_rps * self.avg_output_tokens

    @property
    def peak_input_tps(self) -> float:
        return self.peak_rps * self.avg_input_tokens


@dataclass
class Hardware:
    """单卡/单副本的实际能力。必须实测。"""
    vram_gib: float               # 显存
    weights_gib: float            # 模型权重占用
    overhead_gib: float = 2.0     # 运行时开销，经验值 ~2GiB
    kv_per_seq_gib: float = 1.0   # 单序列 KV 占用（随上下文长度增长）
    measured_tps_at_slo: float = 0.0   # ★ 目标延迟下实测的 token/秒，不是峰值
    gpu_hour_price: float = 3.0


@dataclass
class Plan:
    concurrent_per_replica: int
    replicas_by_concurrency: int
    replicas_by_throughput: int
    replicas_total: int
    monthly_cost: float
    warnings: List[str]

    def report(self) -> str:
        lines = [
            f"  单副本可容纳并发 : {self.concurrent_per_replica}",
            f"  按并发算的副本数 : {self.replicas_by_concurrency}",
            f"  按吞吐算的副本数 : {self.replicas_by_throughput}",
            f"  最终副本数(含热备): {self.replicas_total}",
            f"  月成本(估算)     : ${self.monthly_cost:,.0f}",
        ]
        if self.warnings:
            lines.append("  ⚠ 需要你先处理的问题：")
            lines += [f"    · {w}" for w in self.warnings]
        return "\n".join(lines)


SAFETY = 1.3          # 30% 余量
PLAN_RATIO = 0.70     # 规划值取实测饱和点的 70%


def plan_capacity(w: Workload, h: Hardware,
                  slo_p95_ttft_ms: Optional[float] = None,
                  spare_replicas: int = 1) -> Plan:
    warnings: List[str] = []

    # ---- 陷阱 1：吞吐没在目标延迟下测
    if h.measured_tps_at_slo <= 0:
        warnings.append(
            "measured_tps_at_slo 未填。必须用「目标延迟下」的实测吞吐，"
            "峰值吞吐往往是在延迟已经崩了的情况下测出来的，会低估一倍以上")

    # ---- 陷阱 3：KV cache 装不下
    kv_room = h.vram_gib - h.weights_gib - h.overhead_gib
    if kv_room <= 0:
        warnings.append(
            f"显存不够：{h.vram_gib} - 权重 {h.weights_gib} - 开销 {h.overhead_gib} "
            f"= {kv_room:.1f}GiB，连一份 KV cache 都放不下")
        concurrent = 0
    else:
        concurrent = int(kv_room // h.kv_per_seq_gib)
        if concurrent <= 0:
            warnings.append("KV cache 余量不足一个序列，等于无法并发")

    # 按并发算（用利特尔法则换算成「同时在跑的请求数」，不是 rps）
    peak_conc = w.peak_concurrency(h.measured_tps_at_slo)
    if concurrent > 0 and peak_conc > 0:
        usable = concurrent * PLAN_RATIO        # 只用到 70%，超过后延迟陡升
        replicas_c = max(1, int(_ceil(peak_conc / usable))) if usable > 0 else 0
    else:
        replicas_c = 0

    # 按吞吐算
    if h.measured_tps_at_slo > 0:
        usable_tps = h.measured_tps_at_slo * PLAN_RATIO
        replicas_t = max(1, int(_ceil(w.peak_output_tps * SAFETY / usable_tps)))
    else:
        replicas_t = 0
        warnings.append("无法计算吞吐需求，副本数只能按并发估，不可信")

    total = max(replicas_c, replicas_t) + spare_replicas
    cost = total * h.gpu_hour_price * 730

    return Plan(concurrent, replicas_c, replicas_t, total, cost, warnings)


def _ceil(x: float) -> float:
    import math
    return math.ceil(x)


def diagnose_queue_depth(depths: List[float]) -> str:
    """队列深度是并发问题的第一现场。

    比 GPU 利用率可靠：利用率在正常和过载时都高，队列深度只会在过载时持续涨。
    """
    if not depths:
        return "没有数据"
    first, last = depths[0], depths[-1]
    avg = sum(depths) / len(depths)
    if last > first * 1.5 and last > 5:
        return (f"队列在持续增长（{first:.0f} → {last:.0f}），"
                f"已经过了饱和点。这是过载的确诊信号，不是抖动")
    if avg > 10:
        return f"队列长期偏高（均值 {avg:.0f}），贴近饱和，该扩容了"
    return f"队列平稳（均值 {avg:.0f}），未饱和"


def diagnose_kv(cache_util: float) -> str:
    """KV cache 使用率比 GPU 利用率更早报警。"""
    if cache_util >= 0.95:
        return "KV cache 接近打满，即将触发抢占/OOM"
    if cache_util >= 0.85:
        return "KV cache 偏高，延迟会开始上升"
    if cache_util >= 0.70:
        return "KV cache 在规划值附近，属正常高位"
    return "KV cache 充裕"


def why_gpu_util_alone_is_wrong(util: float, queue: float, kv: float) -> str:
    """解释为什么不能只看 GPU 利用率扩缩容。"""
    if util > 0.9 and queue < 2 and kv < 0.5:
        return "利用率高但队列短、KV 松 → 是正常满载，不是过载，别急着扩"
    if util < 0.5 and queue > 10:
        return "利用率低但队列长 → 瓶颈不在 GPU（可能在网关、网络或存储）"
    if util > 0.9 and queue > 10:
        return "利用率高 + 队列长 → 真过载，该扩容了"
    return "各项指标无矛盾"
