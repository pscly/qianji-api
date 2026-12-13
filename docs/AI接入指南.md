# 给 AI / Agent 的接入指南

这份文档写给「要拿这个服务干活的模型或脚本」，不是给人看的介绍。
目标是：**读完这一页就能正确调用，不需要再猜字段、不会再踩账本隔离的坑。**

服务地址默认 `http://127.0.0.1:50011`（局域网访问时把主机名换成服务器的内网 IP）。
如果部署时设了 `QIANJI_API_KEY`，每个请求都要带 `X-API-Key: <key>`。

---

## 0. 三个必须先知道的事实

**① 账单 ID 是字符串。** 19 位整数按 JSON number 传会丢精度，所有接口进出都是字符串。

**② 分类按账本隔离。** 钱迹每个账本有**独立的一套分类**，同名但 ID 不同：

```
三餐   日常账本 41793735   /  小共享 118735307
零食   日常账本 41793736   /  小共享 118735308
```

用错 ID 会把账记到另一个账本。**所以新增时优先直接传分类名**，服务会按目标账本解析；
传 ID 时会校验归属，不匹配直接报错并告诉你正确归属。

**③ 金额永远是正数，方向由 `type` 决定。** `type=0` 支出、`1` 收入、`2` 转账、`3` 不计入。

---

## 1. 第一次接入：先看有哪些东西可用

```http
GET /api/v1/options?book_id=-1
```

返回这个账本能用的全部选项：

```json
{
  "book_id": -1,
  "book_name": "日常账本",
  "books": [{"book_id": -1, "name": "日常账本"}],
  "expense_categories": [{"id": 41793735, "name": "三餐", "type": 0}],
  "income_categories":  [{"id": 41793743, "name": "工资", "type": 1}],
  "assets": [{"id": 1743872302548, "name": "现金", "kind": "fund", "money": 0}]
}
```

**只用这一个接口就能拿到新增所需的全部 ID**，不需要再拉 `/meta` 自己过滤。

---

## 2. 查询

```http
GET /api/v1/bills?since=2026-12-01&until=2026-12-31&type=0&limit=50&order=time_desc
```

常用参数：

| 参数 | 说明 |
|---|---|
| `since` / `until` | `YYYY-MM-DD` 或秒级时间戳；纯日期时 `until` 含当天 23:59:59 |
| `book_id` | 账本 ID |
| `type` | 0支出 1收入 2转账 3不计入 |
| `cateid` / `assetid` | 分类 / 资产 ID |
| `tag` | 标签名 |
| `q` | 备注关键词 |
| `min_amount` / `max_amount` | 按金额**绝对值**过滤 |
| `order` | `time_desc`(默认) `time_asc` `amount_desc` `amount_asc` `updated_desc` |
| `limit` / `offset` | 分页，`limit` 上限 1000 |
| `fields` | 逗号分隔，只返回这些字段（省 token） |

返回 `{items, total, limit, offset, has_more}`。翻页看 `has_more`。

**省 token 技巧**：只要必要字段时加 `fields=id,time,money,remark`。

### 汇总类（不用自己算）

| 用途 | 调用 |
|---|---|
| 一页摘要（给模型看） | `GET /api/v1/digest?since=2026-12-01&until=2026-12-31` |
| **本期 vs 上期** | `GET /api/v1/compare?since=2026-12-01&until=2026-12-31` |
| 本月/本年/累计 | `GET /api/v1/stats/overview` |
| 某月汇总 | `GET /api/v1/stats/monthly?month=2026-12` |
| 分类结构 | `GET /api/v1/stats/by-category?since=…` |
| 资产结构 | `GET /api/v1/stats/by-asset?since=…` |
| 每日序列 | `GET /api/v1/stats/daily?since=…` |
| 月度趋势 | `GET /api/v1/stats/trend?months=6` |
| 星期分布 | `GET /api/v1/stats/weekday` |
| 记账习惯洞察 | `GET /api/v1/stats/insights` |
| 资产负债 | `GET /api/v1/balance` |
| **预算执行** | `GET /api/v1/budget?year=2026&month=12` |
| 有预算的月份 | `GET /api/v1/budget/months` |

这些统计接口大多支持 `book_id`。

**`digest` 已经包含**：汇总、分类 Top 8、最大单笔、最近 N 条，
给了 `since`/`until` 时还会附上**上一段等长区间**的汇总（`previous`）。
所以「这个月比上个月多花了多少」不用自己再查一次。

**`compare`** 更直接：自动取紧邻的等长上一段，返回 `diff` 与 `pct`。
上期为 0 时 `pct` 返回 `null`（不报错也不给无穷大）。

**预算** `GET /api/v1/budget` 给出额度 vs 已用：

```json
{"total_budget": 3500, "total_used": 1576.62, "total_remaining": 1923.38,
 "total_used_pct": 45.0,
 "items": [{"book_id": 174…, "budget": 3500, "used": 1576.62,
            "remaining": 1923.38, "used_pct": 45.0, "status": "ok"}]}
```

`status` 三档：`ok` 正常、`near` ≥80%、`over` 已超支。
预算数据需要先用 `import-local` 从客户端库导入（上游 `budget/list` 的参数没法用）。

---

## 3. 新增（最容易出错）

**先预览，再提交**：

```http
POST /api/v1/bills?dry_run=true
Content-Type: application/json

{"money": 25.5, "cateid": "三餐", "assetid": "微信", "remark": "午饭"}
```

返回 `would_create`，看一眼金额/分类/时间对不对，确认后去掉 `dry_run`：

```http
POST /api/v1/bills

{"money": 25.5, "cateid": "三餐", "assetid": "微信", "remark": "午饭"}
```

→ `201 Created`，返回新账单 `id`。

- `cateid` / `assetid` **传名字或 ID 都行**
- `book_id` 默认 `-1`（日常账本）
- `bill_time` 不填就是现在
- 批量：`POST /api/v1/bills/batch-create`，`{"items": [...]}`，最多 200 条

**防重复**：脚本或 agent 可能重试。带上 `Idempotency-Key: <任意唯一串>` 头，
同一个 key 24 小时内只会真正创建一次，重试会返回 `200` + `idempotent_replay: true`。
不确定会不会重试时，一律建议带上。

**如果报 `分类 X 属于账本 Y，不是目标账本 Z`**：说明你用了别的账本的分类 ID，
换成目标账本的名字（如 `"三餐"`）让服务自己解析。

---

## 4. 修改

```http
PATCH /api/v1/bills/{id}?dry_run=true

{"remark": "改后的备注"}
```

返回 `diff`（哪些字段从什么变成什么）。确认后去掉 `dry_run`。

- 只传要改的字段，没传的原样保留
- 字段校验严格：`money>0`、`type 0–11`、`remark ≤500`、`tags ≤20`，写错字段名直接 422
- 批量：`POST /api/v1/bills/batch`，`{"ids": [...], "patch": {...}}`
- 改错了：`POST /api/v1/bills/{id}/undo` 回滚上一次修改

---

## 5. 删除

```http
DELETE /api/v1/bills/{id}?dry_run=true     # 先预览
DELETE /api/v1/bills/{id}                  # 真删
```

批量：`POST /api/v1/bills/batch-delete`，`{"ids": [...]}`

删错了可以恢复（从删除审计重建）：

```http
POST /api/v1/bills/{id}/restore
```

---

## 6. 导出

```http
GET /api/v1/export?format=md&since=2026-12-01
```

| format | 用途 |
|---|---|
| `csv` | Excel 直接打开（带 BOM） |
| `json` | 结构化，带 `total` / `truncated` |
| `jsonl` | 每行一条，**最适合流式喂给模型** |
| `md` | 可读报表，含收支汇总与表格 |

加 `download=true` 变成附件下载。
响应头 `X-Total-Count` 是命中总数，被 `limit` 截断时会带 `X-Result-Truncated: true`。

---

## 7. 备份

```http
POST /api/v1/backup                      # 立即备份
GET  /api/v1/backup                      # 看备份列表
POST /api/v1/backup/{name}/restore?confirm=true   # 从备份恢复
```

- 服务启动时、以及之后每 24 小时会自动备份，保留最近 14 份
- 恢复前会自动给当前库做一份安全副本，恢复错了还能退回去
- 恢复必须显式带 `confirm=true`，否则 400

CLI：

```bash
qianji backup                                  # 立即备份
qianji backup --list                           # 看列表
qianji backup --restore <备份文件名> --yes      # 恢复（会覆盖当前库）
```

`--restore` 不带 `--yes` 时会拒绝执行并提示，避免误操作。

---

## 8. 图片

```http
GET /api/v1/bills/{id}/images            # 拿到三种尺寸的直链
GET /api/v1/image/{key}?style=medium     # 代理取图（带缓存）
```

账单里的 `images` 是七牛私有桶的 key，**裸拼 URL 会 401**，必须带样式后缀
（`!webpsmall240` / `!webpmd640` / `!webporigin`）。用 `/images` 接口拿现成的，
或者直接用 `/image/{key}` 代理，不用自己拼。

---

## 9. 错误处理

所有错误都是：

```json
{"ok": false, "error": "人话说明"}
```

| HTTP | 含义 | 该怎么办 |
|---|---|---|
| 400 | 参数不合法 | 看 `error` 改参数 |
| 401 | 未登录 / 密钥错 | 检查 `X-API-Key`，或先登录钱迹 |
| 404 | 资源不存在 | 账单 ID 错了，或已删除 |
| 422 | 字段校验失败 | 看 `detail` 里哪个字段不合法 |
| 502 | 上游（钱迹服务器）报错 | 稍后重试；带 `ec` 时是上游业务错误 |

---

## 10. 一次完整的「记一笔」流程

```bash
# 1) 看有哪些分类和资产
curl "http://127.0.0.1:50011/api/v1/options?book_id=-1"

# 2) 预览
curl -X POST "http://127.0.0.1:50011/api/v1/bills?dry_run=true" \
  -H "Content-Type: application/json" \
  -d '{"money": 25.5, "cateid": "三餐", "assetid": "微信", "remark": "午饭"}'

# 3) 确认后提交
curl -X POST "http://127.0.0.1:50011/api/v1/bills" \
  -H "Content-Type: application/json" \
  -d '{"money": 25.5, "cateid": "三餐", "assetid": "微信", "remark": "午饭"}'

# 4) 验证
curl "http://127.0.0.1:50011/api/v1/bills?q=午饭&limit=1"
```

用 CLI 更短：

```bash
qianji options                                   # 看有哪些分类和资产
qianji add --money 25.5 --cate 三餐 --asset 微信 --remark 午饭 --dry-run
qianji add --money 25.5 --cate 三餐 --asset 微信 --remark 午饭
qianji bills --q 午饭 --limit 1                  # 验证
qianji delete --id <账单ID> --dry-run            # 删之前也先预览
qianji delete --id <账单ID>
qianji restore <账单ID>                          # 删错了恢复
qianji export --format jsonl --since 2026-12-01 -o 12月.jsonl
qianji backup                                    # 立即备份
qianji backup --list                             # 看备份列表
qianji digest --since 2026-12-01                  # 一页摘要给模型
```

所有 CLI 命令都支持 `--json` 输出，方便脚本解析；连远程实例用
`--base http://host:50011 --api-key <key>`。

---

## 11. 给模型的提示词模板

把下面这段连同 `BASE_URL` 一起给模型，它就能自己干活：

```
你可以调用钱迹账单服务的 HTTP 接口。Base URL: http://127.0.0.1:50011

规则：
1. 账单 ID 一律当字符串处理。
2. 分类按账本隔离，同名不同 ID。新增时 cateid/assetid 直接传中文名，
   不要自己从 meta 里翻 ID。
3. 任何写操作（新增/修改/删除）先用 ?dry_run=true 预览，确认无误再提交。
4. 金额永远传正数，方向用 type：0支出 1收入 2转账 3不计入。
5. 先调 GET /api/v1/options 拿到当前账本的分类和资产。

常用调用：
- 看可选项：GET /api/v1/options?book_id=-1
- 查账单：  GET /api/v1/bills?since=2026-12-01&type=0&limit=50
- 一页摘要：GET /api/v1/digest?since=2026-12-01
- 新增：    POST /api/v1/bills  {"money":25.5,"cateid":"三餐","assetid":"微信"}
- 修改：    PATCH /api/v1/bills/{id}?dry_run=true  {"remark":"新备注"}
- 删除：    DELETE /api/v1/bills/{id}
- 导出：    GET /api/v1/export?format=jsonl&since=2026-12-01
```


---

## 12. 用本服务内置的 AI 助手

如果你不想自己接模型，服务里已经有一个带工具调用的 AI 助手（网页 `/#ai`）。
它对外就是一个 SSE 接口，你也可以拿它当「会查账单的模型网关」：

```http
POST /api/v1/ai/chat
Content-Type: application/json

{
  "messages": [{"role": "user", "content": "这个月外卖花了多少？比上月多吗"}],
  "model": "glm-5.3",
  "conversation_id": "可选，不传自动生成"
}
```

返回 `text/event-stream`，事件类型：

| 事件 | 含义 |
|---|---|
| `start` | 会话开始，带 `model` 与 `conversation_id` |
| `reasoning` | 模型的思考增量（可折叠展示） |
| `delta` | 正文增量 |
| `tool_call` | 模型要调工具，带 `name` 与 `arguments` |
| `tool_result` | 工具返回，带 `summary` 与 `preview` |
| `usage` | 本次 token 用量与耗时 |
| `done` | 完整回答文本 |
| `error` | 出错信息 |

模型能用的工具（服务端直连本地账单库，不需要你把数据再喂进去）：
`overview`、`query_bills`、`stats_by_category`、`stats_trend`、`stats_daily`、
`insights`、`budget`、`balance`、`list_books`、`upstream_usage`、`knowledge`。

另外三个只读接口适合外部 Agent 使用：

```http
GET /api/v1/ai/knowledge      # 一份聚合好的「账单知识库」快照，直接当上下文
GET /api/v1/ai/usage          # 中转站余额/每日消耗 + 本地 token 账
GET /api/v1/ai/conversations  # 历史会话列表
```

日期参数一律 `YYYY-MM-DD`；写 `YYYY-MM` 会被工具自动补成当月首/末日。

### 命令行更快

```bash
python -m qianji_api ai-usage                  # 中转站余额 + 今日/累计消耗 + 各模型花费
python -m qianji_api ai-knowledge --json       # 知识库快照，直接当上下文
python -m qianji_api ai-chat "上个月外卖花了多少"
```

`ai-chat` 会把工具调用打到 stderr、正文打到 stdout，方便管道：
`qianji ai-chat "这个月预算还剩多少" --json | jq -r .answer`。
