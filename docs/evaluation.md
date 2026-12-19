# 评测说明

新版主要评测与操作步骤见 [v0.3 四轮对话对照](route-b.md)。这里记录单独的历史实验与底层校验。

## 1. 多轮状态对照

`python -m evaluation.scenarios` 会写入 data/scenarios.json。两组都使用相同模拟订单和规则解析器。对照组每轮创建新会话，实验组保留会话。程序根据最后一步可执行方案自动走确认，比较订单行、操作和目标规格。期望无方案的任务还要验证提交被拒绝。接口异常计失败。

| 只看最后一轮时失败的脚本 | 缺少的信息 |
| --- | --- |
| append | 追加耳机退货时丢掉已选键盘 |
| withdraw_part | 只知道移除温控器，不知道还保留键盘 |
| implicit | “改成青轴”省略了商品名 |
| interruption | 查订单后仍要记住上一次的商品 |
| retain_other | 修改鼠标规格时应保留耳机退货 |

16 条脚本是按已实现能力编写的验收用例。结果只说明这些路径的状态管理作用。示例覆盖有限，拒绝操作也可能源于不理解输入。不要用这组结果推算陌生用户的成功率。

配置本地模型后，先跑 `python -m evaluation.smoke`。完整模型评测需要显式使用 `python -m evaluation.scenarios --live --out data/live.json`。它会对整个用例集发送模型请求，并在临时数据库模拟确认。模型端点不能看到评分答案。请先评估耗时与成本。对比时固定模型、温度、工具预算和脚本，模型与离线规则分别报告。

### v0.2 两轮模型联调记录

用 `deepseek-flash` 的非思考模式完成一次 smoke 测试，使用三个模拟订单。请求数按实际模型响应统计。耗时为客户端观察值，只记录一次，不用于推算延迟分布或模型准确率。

| 用户消息 | 工具顺序 | 请求数 | 总 token（含输入和输出） | 本轮耗时 | 草案 |
|---|---|---:|---:|---:|---|
| 把机械键盘换成青轴，温控器换成 Google Home | list_orders → read_plan → policy → decide | 3 | 3,295 | 1,288 ms | 键盘、温控器 |
| 温控器不换了，键盘照旧 | list_orders → read_plan → decide | 2 | 2,256 | 1,184 ms | 仅键盘 |

两次草案均通过本地规则校验，回执数保持为 0。此处仅测试工具调用与改口，没有进行 16 条脚本的全量云端测评。

## 2. 结构化参考动作回放

使用 [Sierra Research 的 τ²-bench 零售环境](https://github.com/sierra-research/tau2-bench/tree/main/data/tau2/domains/retail) 中的 tasks.json 和 db.json，遵守上游数据许可和使用条件。仓库不包含原始会话与订单。下载后校验两个文件的 SHA-256，预期值见 [replay.py](../evaluation/replay.py)。如果上游 main 已变更，请先定位对应快照，不要跳过校验后与旧结果比较。

```bash
mkdir -p data
base=https://raw.githubusercontent.com/sierra-research/tau2-bench/main/data/tau2/domains/retail
curl -fL "$base/tasks.json" -o data/tasks.json
curl -fL "$base/db.json" -o data/db.json
uv run --frozen python -m evaluation.replay data/tasks.json data/db.json
```

从 114 个任务筛出恰含一次目标写操作且其余操作均为查询或计算的 48 个。按 31 个目标订单分组，开发侧 32 条、留出侧 16 条。此处仅沿用先前的划分记录。两侧都已用参考写操作回放，不能称作盲测。每个 SKU 的每次出现分配独立行号，按原单顺序匹配重复 SKU。任务 105 有两件同 SKU 商品，投影后保留两行。

回放程序从订单库提取商品价格、状态和同品可选规格。将参考操作转换成结构化编辑注入执行服务。检查过期版本不能确认、当前版本回执项目和预期相同、订单标记已受理、重建服务实例后用旧请求拿回同一回执。逐例结果在 evaluation/replay-results.json。未重放身份验证、支付、对话、自然语言约束、完整官方状态或用户模拟器。这个测试只定位执行层适配问题。

## 3. 故障验证

- 24 次并发确认，各自打开数据库连接，应得到唯一申请号。
- 已确认但客户端未获取回执时，重新构造 Service 并重试，结果应相同。
- 插入回执之后用测试触发器中断状态写入，确认整个事务回滚。
- 价格变化后提交必须暂停，重新核对后才能看到新差价。
- 模型返回前撤销方案，旧模型响应不能覆盖用户的新决定。
- 用户明确撤销一件商品且另一件缺货时，旧确认立即失效，新编辑不继承暂停中的商品。
