# AfterCare Agent

在一次对话里为多张订单办理换货、退货申请和待发货商品改规格。用户可以中途撤回一件商品，系统会使旧版本失效，并在提交前重新检查方案。所有操作都在独立的模拟订单副本中完成。

![工作台，用户从两件换货改为仅换键盘](docs/workbench.png)

## 本地运行

使用 Python 3.11–3.14 与 uv，在仓库根目录执行以下命令。

```bash
uv sync --frozen
uv run --frozen python -m aftercare
```

访问 [售后工作台](http://127.0.0.1:8787) 或 [API 文档](http://127.0.0.1:8787/docs)。可用环境变量 AFTERCARE_PORT 改端口。默认使用本地中文规则，运行时无需模型、密钥和独立数据库服务。应用只监听本机。输入模拟信息即可，请勿填真实账号、支付信息或个人隐私。

### 一分钟走完一次改口

1. 点击「键盘换青轴，温控器换 Google Home」，检查 v1 包含两件商品和预估差价。
2. 点击「温控器不换了」。v2 只保留键盘。如果在另一标签页打开过 v1，尝试用旧页面确认，会收到 409 并同步最新状态。
3. 点「确认提交 v2」，再刷新页面，检查回执。继续输入「耳机退货，鼠标改白色」可以处理另外两单。
4. 新建会话，先输入「键盘换茶轴」，再输入「键盘换静音红轴」。缺货时旧草案暂停，不能直接提交。重新说明完整需求，或显式重新核对再确认。

每个会话各有三张演示订单，已送达的可换货或退货，待发货的可改规格。同一订单的多个商品要一起提交，操作类型需一致。同一会话同一订单只能申请一次。这里只创建受理回执，不进行实物出入库、资金结算、真实物流或跨商户调用。

## 接入工具调用模型

支持兼容 Chat Completions 并能输出 `tool_calls` 的端点。按以下格式在项目根目录创建被 Git 忽略的 `.env`。替换示例值，已有环境变量优先。密钥可选。启用后将向配置的服务发送本轮消息、最近六条对话事件和按需查询的模拟订单，可能产生调用费用。

```dotenv
AFTERCARE_MODE=model
LLM_BASE_URL=http://127.0.0.1:1234/v1
LLM_MODEL=your-model-id
```

如需认证，在同一文件中设置 `LLM_API_KEY`。如使用 [DeepSeek 的工具调用接口](https://api-docs.deepseek.com/guides/tool_calls)，可将地址填为 `https://api.deepseek.com`，模型填为 `deepseek-flash`，适配器在该域名上使用非思考模式。先执行 `uv run --frozen python -m evaluation.smoke` 验证两轮模拟对话，随后重启工作台。每轮最多发出六次模型请求。模型异常会暂停草案，界面显示异常类型，不会自动切换到本地规则假装成功。

模型可调用 `list_orders`、`read_plan`、`policy` 和 `decide`。确认端点独立于模型工具集。清空、重新核对、查看订单和售后政策四个固定指令由服务直接处理。离线模式适合给定商品名、明示规格及逗号分隔的操作，不支持自由语言推理。

## 复现与证据

```bash
uv run --frozen python -m unittest discover -s tests -v
uv run --frozen python -m evaluation.scenarios
uv run --frozen ruff check .
```

| 检验 | 观察 | 范围 |
| --- | --- | --- |
| [自建中文脚本](evaluation/scenario-results.json) | 仅最后一轮 11/16，保留结构化草案 16/16 | 同一规则解析器，自建回归用例，包含负例 |
| [公开任务动作回放](evaluation/replay-results.json) | 48/48 执行一致，48/48 拒绝过期确认，48/48 重试回执相同 | 输入已知参考动作，未评测语言理解 |
| [服务测试](tests/test_service.py) | 覆盖并发提交、事务回滚、迟到响应、库存及价格变化、不同会话隔离 | 本地 SQLite 与模拟网络响应 |

另有一次 `deepseek-flash` 两轮工具调用联调，5 次请求后正确移除温控器并保留键盘，未提交业务申请。以上结果不能当作真实模型成功率、官方 τ²-bench 成绩或生产收益。[如何复现、检查反例与理解数据边界](docs/evaluation.md) · [按请求顺序阅读实现](docs/walkthrough.md)

## 边界

本地实验用随机会话令牌隔离订单。令牌存在浏览器本地存储，掌握令牌即可操作会话，未实现生产级账号登录。会话事件与模拟订单按 JSON 保存在本机 SQLite 中，不设置自动删除。应用没有接入长期用户画像、真实退款和生产库存。旧版 `python -m aftercare.demo` 是保留的内存示例，Web 版不依赖它。
