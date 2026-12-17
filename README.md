# 一定会遇到，但没人提前讲的故障

[![tests](https://github.com/McKayDai-MKD/agent-pitfalls/actions/workflows/tests.yml/badge.svg)](https://github.com/McKayDai-MKD/agent-pitfalls/actions/workflows/tests.yml) [![Python](https://img.shields.io/badge/python-3.9%20%7C%203.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](https://github.com/McKayDai-MKD/agent-pitfalls/blob/main/pyproject.toml) [![dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](https://github.com/McKayDai-MKD/agent-pitfalls) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/McKayDai-MKD/agent-pitfalls/blob/main/LICENSE)

约 400 行，零第三方依赖。

这些不是"没设计好"，是**设计时根本不知道它们存在**。每条都写：什么现象、为什么会这样、怎么提前发现。

## 一、结构化输出：语法对不代表语义对

`json.loads` 成功，只证明它是合法 JSON。它可能被截断、被包了围栏、字段缺失、类型漂移、或者**语义全错**。

```bash
python demos/json_cases.py    # 十种坏法逐条跑
```

| # | 现象 | 检测器判定 |
|---|---|---|
| 01 | 正常 | `ok` |
| 02 | 外面包了 ` ```json ` | `fenced`（剥掉了也要记账） |
| 03 | 尾部截断 | `truncated` |
| 04 | JSON 里写注释 | `not_json` |
| 05 | 中文引号混入 | `not_json` |
| 06 | 返回 `null` | `null_top` |
| 07 | 数字写成字符串 | **`ok`——parse 拦不住** |
| 08 | 缺必填字段 | 靠 `require_keys` 拦 |
| 09 | 一次输出两个 JSON | `double_json` |
| 10 | **语义错：总价对不上** | **`ok`——只有业务规则能抓** |

### 最刁钻的是第 10 条

```python
data = {"total": 100, "subtotal": 50, "tax": 13}
# 字段齐全 ✓
# 类型正确 ✓
# 但 50 + 13 ≠ 100
```

**JSON schema 校验的是"形状"，业务规则校验的是"关系"。** 两者都要有，缺一个都拦不住。

代码里 `check_relation()` 就是这层，它管结构校验管不到的地方。

## 二、截断：最会伪装的失败

截断比解析失败危险，因为它**看起来是成功的**。

关键检测只有一条：**末尾不是 `}` 或 `]` 就是截断**。

但这条判据要排除合法标量——`null` / `true` / `123` / `"abc"` 都是完整的。**第一版没排除，把合法的 `null` 判成了截断。**

## 三、容量预估：三个陷阱

```bash
python demos/capacity_cases.py
```

### 陷阱 1：吞吐没在目标延迟下测

峰值吞吐往往是在**延迟已经崩了**的情况下测出来的，用它算会低估一倍以上。

代码里没填 `measured_tps_at_slo` 就**直接返回 0 并报警**，不给可信数字。

### 陷阱 2：只算权重，忘算 KV cache

```
可容纳并发 = (显存 − 权重 − 运行时开销) / 单序列 KV 占用
```

8B 模型 BF16 24GiB 卡的实数：

| 组成 | 占用 |
|---|---|
| 权重 | ~14.9 GiB |
| KV cache（4 并发） | 4 GiB |
| 运行时开销 | ~2 GiB |
| 合计 | ~20.9 GiB |

**并发加到 8，KV 翻倍到 8 GiB，总共 24.9 GiB——装不下了。**

模型没变，变的是并发。

### 陷阱 3：用平均流量而不是峰值

演示里同一套硬件：

| 流量 | 副本数 | 月成本 |
|---|---|---|
| 平均 6 rps | 4 | $8,760 |
| 峰值 30 rps | 13 | $28,470 |

**差 9 个副本。** 按平均值规划，大促当天必崩。

### 并发不等于 rps

这是最容易搞错的一步。**并发 = 到达率 × 处理时长**（利特尔法则）。

第一版直接用 rps 当并发数，算出"2 个副本就够"——而单副本明明只装得下 7 个并发，明显矛盾。

## 四、并发诊断：别只看 GPU 利用率

| 场景 | util | queue | kv | 判断 |
|---|---|---|---|---|
| 满载但健康 | 95% | 1 | 40% | 正常满载，别急着扩 |
| 真过载 | 95% | 20 | 92% | 该扩容了 |
| **瓶颈不在 GPU** | **35%** | **20** | 50% | **瓶颈在网关/网络/存储** |

**利用率在正常和过载时都高，不能作为唯一判据。** 用队列深度 + KV cache 使用率联合判断。

队列深度是过载的确诊信号：**持续增长 ≠ 抖动**。

## 五、状态恢复：幂等键不能随机

| 错误 | 后果 |
|---|---|
| 用 `uuid4()` 生成幂等键 | 每次重试键都不同，下游无法去重，**且不报错** |
| checkpoint 早于副作用落盘 | 恢复后重复执行副作用 |
| 存档不带结构版本号 | 结构变了静默丢数据 |

幂等键必须**锚定 `run_id` + 步号**。这是最容易犯、又最不容易发现的错误。

存档断裂的更详细实测见 [fsm-replay-limits](https://github.com/McKayDai-MKD/fsm-replay-limits)。

## 它主张什么

1. **"没抛异常"不等于成功**。截断是唯一的"成功返回但结果残缺"。
2. **结构校验和业务校验都要有**。前者管形状，后者管关系。
3. **容量按 token 算，不按请求数；用峰值，不用平均。**
4. **并发 = 到达率 × 处理时长**，不是 rps。
5. **扩缩容看队列深度 + KV，别只看 GPU 利用率。**

## 它不主张什么

- 不是完整的可观测性方案（这里只讲怎么**发现**，不讲怎么搭监控）
- 不绑任何框架或模型网关
- 容量公式的输入必须来自你自己的实测——示例数字只是量级参考

## 同系列仓库

每个仓库的主张各不相同，但共同的前提是：把决定权交给模型之前，先想清楚出了事谁负责。

这一组仓库在回答同一件事：**智能体把多少决定权交出去，责任怎么跟上。** 每个仓库只管其中一段，可以单独使用。

| 仓库 | 管哪一段 |
|---|---|
| [`agent-pitfalls`](https://github.com/McKayDai-MKD/agent-pitfalls)（本仓库） | 一定会撞上的故障集：结构化输出、截断、容量预估、并发诊断、状态恢复 |
| [`agent-permission-guard`](https://github.com/McKayDai-MKD/agent-permission-guard) | 流程边界：模型想出来的流程能不能执行（许可校验） |
| [`goal-loop-budget`](https://github.com/McKayDai-MKD/goal-loop-budget) | 什么时候停下来问人：达标循环与预算 |
| [`fsm-replay-limits`](https://github.com/McKayDai-MKD/fsm-replay-limits) | 存档能撑住多少次改动：状态机存档与回放 |
| [`rag-cited`](https://github.com/McKayDai-MKD/rag-cited) | 答案的责任：说得对不对、出处在哪、不知道就说不知道 |
| [`copilot-mcp`](https://github.com/McKayDai-MKD/copilot-mcp) | 数据边界：一次工具调用能看到什么 |

## 许可

MIT

## 适用范围与限制

- **这是案例集，不是修复库。** 每条给现象、原因、发现方法；修复方式取决于你的技术栈。
- 目前收录的都是**在真实项目里撞过**的，不是网上汇总的。因此数量少但可信。
- 覆盖面限于结构化输出、容量上限两类问题；检索、并发、成本这三类还没写。
- 十种坏法可以逐条跑（`python demos/json_cases.py`），但它们是**演示**，不是测试套件——测试在 `tests/` 里。
