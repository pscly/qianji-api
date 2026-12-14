# 钱迹账单 API（qianji-api）

把钱迹 App 的同步协议逆向出来后，做成一个自托管的 HTTP 服务：
**账单查询 + 统计聚合 + 账单修改**，带一个人看的账单台和一个 API 文档站。

> 仅用于读取和管理**自己账号**的记账数据。协议来自对官方客户端的静态分析，不修改客户端、不绕过付费、不涉及他人数据。

## 它解决什么问题

钱迹官方没有开放 API，账单数据只能通过 App 看。这个服务把 App 内部使用的同步协议复现成普通 HTTP 接口，于是：

- 可以用 `curl` / Python 脚本随时取数据
- 可以把账单接进自己的报表、看板、AI Agent
- 可以在网页上按条件筛选、批量修改、改错了撤销

## 功能

| 能力 | 说明 |
|---|---|
| 网页登录 | 打开网页输入钱迹账号密码即可用，不用改配置文件 |
| 账单查询 | 多条件筛选（时间/账本/类型/分类/资产/标签/关键词/金额区间）、排序、分页、字段裁剪；同名分类跨账本可用 `cateids` 一次过滤 |
| 统计聚合 | 总览、月度、分类、资产、标签、每日、月度趋势、星期分布、记账洞察 |
| 账单修改 | 单笔 / 批量修改，**支持 dry-run 预览**，改错可**撤销** |
| **账单新增** | 单笔 / 批量新增，带 dry-run 预览；自动生成 19 位 ID |
| **账单删除** | 单笔 / 批量删除，记审计，**可从删除审计恢复** |
| **预算** | 额度 vs 实际支出，含使用率三档与超支提示 |
| **凭证图片** | 三种尺寸直链 + 本地缓存代理，网页里可直接看大图 |
| **导出** | csv / json / jsonl / md 四种格式，可按任意筛选条件导出 |
| 审计与备份 | 每次修改留 before/after 快照；每日自动备份，可从备份恢复 |
| **命令行** | 全部接口都有 CLI，`--json` 输出，方便脚本与 AI 调用 |
| **AI 助手** | 独立栏目：自然语言问账单，模型自己调工具查库；带中转站余额/消耗看板 |
| 页面 | 账单台（六个视图）+ API 文档站 + Swagger |

查询、修改、**新增**、**删除**、备份、导出全都有对应的接口与 CLI，方便直接接 AI。

## 快速开始

### 方式一：Docker Compose（推荐，最稳）

```bash
git clone https://github.com/pscly/qianji-api.git
cd qianji-api
docker compose up -d --build
```

浏览器打开 **http://localhost:50011** ，输入你的**钱迹账号和密码**登录即可。

### 方式二：预构建镜像（GHCR）

本仓库的 CI 会把镜像发布到 GitHub 容器仓库，如果你的网络能拉：

```bash
docker run -d --name qianji-api \
  -p 50011:50011 \
  -v qianji-data:/data \
  --restart unless-stopped \
  ghcr.io/pscly/qianji-api:latest
```

### 方式三：本地跑（不用 Docker）

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m qianji_api serve
```

打开 http://127.0.0.1:50011 登录。

### 登录说明

三种方式都**不需要任何配置文件**：第一次打开网页时会出现登录卡片，填钱迹 App 的邮箱和密码即可。

| 想做的事 | 怎么做 |
|---|---|
| 首次登录 | 网页上填邮箱 + 密码 |
| 换账号 | 侧栏左下角点 ⏻ 登出，再登录另一个账号 |
| 不想在网页登录 | 配 `QIANJI_EMAIL` / `QIANJI_PASSWORD` 环境变量，开机即用 |
| 给服务加访问口令 | 配 `QIANJI_API_KEY`，网页会先要求输入它 |
| 让别的网页直接调 | 配 `QIANJI_CORS_ORIGINS=http://a.com,http://b.com`（默认关闭） |

登录状态与账单数据都保存在数据卷里，容器重启不用重新登录。

> 登出会**清空本地的账单缓存与审计记录**，避免换账号后看到上一个账号的数据。

## 协议要点（逆向结论）

### 请求形态

```
POST https://api.qianjiapp.com/{ctrl}/{act}
Content-Type: application/x-www-form-urlencoded
```

动作放在请求头，参数放在 body。

### 签名

```
reqidv2  = MD5(uuid4())
encreqid = MD5(reqidv2 + "michaeljackson")
tok      = MD5(reqidv2 + "1172020" + ctrl + encreqid + act)
```

`reqidv2` 与 `tok` 各自作为同名请求头。密码以 `MD5(明文)` 提交。

> 判据：算法不对时上游固定返回 `{"ec":400404,"em":"verify failed (wrong)"}`；
> 公式正确后 400404 消失，只剩业务错误码。

### 账单读取

唯一入口是 `syncv2/pull`（没有列表 / 按 ID 查询接口）：

```
bookid=-1              # -1 一次遍历所有账本
lasttimes={"-1":0}     # 每账本增量水位，JSON 字符串
pageoffset=0
pagesign=""
```

响应含 `changes / deletes / lasttimes / hasmore / bookid / pageoffset / pagesign`，
**下一页游标必须原样回传，不能本地自增**。

### 账单修改（关键坑）

```
v = json.dumps({"bills": {"changelist": json.dumps([完整账单字典])}})   # 双层 JSON 编码
```

并且账单里的 `status` **必须是 `2`**。

用 `status=1` 提交时上游返回 `ec=200`、`has_failed=false`，但
`sync_result.bill.update_ids` 为空——**静默忽略，什么都没改**。
这条是反复「改 → 全量同步回读 → 比对」才确认的，也是本项目最容易踩的坑。

### 账单图片（关键坑）

账单里的 `images` 是**私有七牛空间**的 key，直接拼地址会失败：

```
http://billimg.qianjiapp.com/<key>          → 401 {"error":"download token is necessary"}
http://billimg.qianjiapp.com/<key>!webporigin → 200 原图（1440×3200）
```

即 URL **必须带图片样式后缀**。七牛对样式化请求走公开缓存，不需要签名，
而签名用的 AK/SK 既不在客户端里、也没有接口能取到。

三个可用样式（来自客户端 `app.so` 常量）：

| 样式 | 尺寸 | 用途 |
|---|---|---|
| `!webpsmall240` | 240×240 | 列表缩略图 |
| `!webpmd640` | 640×640 | 详情预览 |
| `!webporigin` | 原图 | 点开看大图 |

本服务的 `/api/v1/image/{key}` 会自动补样式并落本地缓存，网页里直接用它。

> 图片缓存有数量上限（默认 2000 张，按最久未访问淘汰），不会把磁盘塞满。
> 设了 `QIANJI_API_KEY` 时，网页会先用密钥换一个 HttpOnly Cookie——
> 浏览器的 `<img>` 带不上自定义请求头，没有 Cookie 通道图片会全部 401。

## 接口一览

完整参数与示例见 `/api` 文档站。

```
GET    /api/v1/health              健康检查与登录态
GET    /api/v1/meta                账本/资产/分类/类型 + 名称映射
POST   /api/v1/sync                同步（?full=true 全量）
POST   /api/v1/auth/login          账号密码换 token
POST   /api/v1/auth/logout         登出并清空本地凭据

GET    /api/v1/bills               主查询（多条件+排序+分页+fields 裁剪）
GET    /api/v1/bills/latest        最新账单
GET    /api/v1/bills/{id}          账单详情
GET    /api/v1/bills/{id}/images   凭证图片清单（小/中/原图直链）
GET    /api/v1/image/{key}         图片代理（带缓存，可直接放进 img src）
GET    /api/v1/images/cache        图片缓存状态（DELETE 清空）

GET    /api/v1/stats/overview      总览
GET    /api/v1/stats/monthly       月度汇总
GET    /api/v1/stats/insights      记账洞察
GET    /api/v1/stats/filtered      当前筛选条件下的收支小结
GET    /api/v1/stats/by-category   按分类
GET    /api/v1/stats/by-asset      按资产
GET    /api/v1/stats/by-tag        按标签
GET    /api/v1/stats/daily         按天
GET    /api/v1/stats/trend         月度趋势
GET    /api/v1/stats/weekday       星期分布
GET    /api/v1/digest              给 AI 的一页摘要

GET    /api/v1/books|assets|categories|tags

PATCH  /api/v1/bills/{id}          改单笔（?dry_run=true 预览）
POST   /api/v1/bills/batch         批量改（≤200 条）
POST   /api/v1/bills/{id}/undo     撤销上次修改
GET    /api/v1/audit               修改审计日志

GET    /api/v1/export              导出（csv / json / jsonl / md）
GET    /api/v1/export/csv          [兼容] 只导出 CSV
POST   /api/v1/auth/session        用访问密钥换 HttpOnly Cookie（浏览器取图用）
DELETE /api/v1/auth/session        清除该 Cookie
GET    /api/v1/options             新增时可选的分类/资产（按账本组织）
POST   /api/v1/bills               新增一笔（?dry_run=true 预览）
POST   /api/v1/bills/batch-create  批量新增
DELETE /api/v1/bills/{id}          删除一笔（?dry_run=true 预览）
POST   /api/v1/bills/batch-delete  批量删除
POST   /api/v1/bills/{id}/restore  恢复被删除的账单
POST   /api/v1/import/local        从本机客户端库离线导入
POST   /api/v1/backup              立即备份；GET 列备份；POST /{name}/restore 恢复
POST   /api/v1/raw/{ctrl}/{act}    透传任意上游接口

POST   /api/v1/backup              立即备份
GET    /api/v1/backup              备份列表
POST   /api/v1/backup/{name}/restore?confirm=true   从备份恢复

GET    /api/v1/ai/config           AI 模型列表、出厂默认与「上次选过的模型」
POST   /api/v1/ai/model            记住用户选择的模型（跨会话/跨设备）
GET    /api/v1/ai/usage            中转站余额/每日消耗 + 本地 token 账
GET    /api/v1/ai/knowledge        账单知识库快照（模型上下文）
POST   /api/v1/ai/chat             AI 对话（SSE 流式 + 工具调用）
GET    /api/v1/ai/conversations    历史会话；/{id} 读、DELETE 删
```

### 约定

- 成功 `{"ok": true, ...}`；失败 `{"ok": false, "error": "..."}`
- 账单 ID 是 19 位整数，**一律字符串**（按 JSON number 会丢精度）
- 金额为正数，方向由 `type` 决定：`0` 支出 / `1` 收入 / `2` 转账 / `3` 不计入
- 查询走本地缓存，超过 `300s` 自动增量同步；加 `refresh=true` 强制先同步

## 命令行

内置 CLI，默认连正在运行的服务（复用登录态），所有命令支持 `--json`。

```bash
python -m qianji_api status
python -m qianji_api bills --month 2026-12 --limit 20
python -m qianji_api bills --type 0 --min-amount 500 --json
python -m qianji_api search 外卖
python -m qianji_api stats monthly --month 2026-12
python -m qianji_api stats insights
python -m qianji_api digest --since 2026-12-01        # 给 AI 的一页摘要
python -m qianji_api export --format md --since 2026-12-01 -o 12月.md
python -m qianji_api export --format jsonl -o all.jsonl
python -m qianji_api images <账单ID> --style origin --download
python -m qianji_api sync
python -m qianji_api budget                      # 预算执行情况（可加 --month 2026-10）
python -m qianji_api options                     # 先看可选的分类/资产（AI 友好）
python -m qianji_api add --money 25.5 --cate 三餐 --asset 微信 --remark 午饭   # 用名字最省事
python -m qianji_api add --money 25.5 --cate 41793735 --assetid 1743872302548 --dry-run  # 用 ID + 预览
python -m qianji_api add-batch 账单.json           # 批量新增（- 读 stdin）
python -m qianji_api delete --id 1797092787580000001
python -m qianji_api delete --ids id1,id2
python -m qianji_api restore 1797092787580000001   # 恢复被删的
python -m qianji_api import-local                  # 从本机客户端库离线导入
python -m qianji_api backup --list                 # 备份列表（不带 --list 就是立即备份）
python -m qianji_api ai-usage                      # 中转站余额 / 今日消耗 / 各模型花费
python -m qianji_api ai-knowledge                  # 账单知识库快照（直接喂给 Agent 当上下文）
python -m qianji_api ai-chat "上个月吃饭花了多少"    # 流式对话，工具调用过程可见
python -m qianji_api serve --port 50011
```

`ai-usage` / `ai-knowledge` / `ai-chat` 连的是服务端的 AI 能力，密钥留在服务端，
所以本机（或任何能访问服务的机器）不需要再配一份模型 Key。

连远程实例：`--base http://host:50011 --api-key <key>`。
`digest` 输出 Markdown，`bills --json` / `export --format jsonl` 输出机器可读格式。

## 页面

**登录门**：未登录时整页显示登录卡片，填邮箱密码即进入；服务端设了 `QIANJI_API_KEY` 时先要求输入密钥。登录后侧栏左下角显示当前账号，点 ⏻ 可登出（会二次确认）。

**账单台** 左侧窄栏导航（六个视图）：

- **概览**：净资产 hero + 本月收支 + AI 入口 + 趋势卡（上周/本周/上月/本月/近 3 月/今年/近 12 月 × 日/周/月粒度），净资产曲线与支出构成跟随同一跨度与粒度；进行中的周期只画到今天，不显示未来空白格+ 分类环形图（图例可点下钻）+ 最近账单 + 可点击的记账洞察
- **账单**：快捷时间 + 10 字段高级筛选 + 筛选小结 + 表格（排序/多选/批量改）+ 详情抽屉 + 编辑预览
- **分析**：连续记账/日均/环比/最大单笔 + 异常支出提醒 + 分类榜 + 资产分布 + 星期分布 + 12 月趋势
- **预算**：月度预算额度 vs 实际，三档进度条（正常/接近/超支）
- **操作历史**：审计记录分页，可撤销
- **AI 助手**：左对话右信息栏；工具调用过程可见，余额与知识库实时刷新

**API 文档站** `/api`：侧栏分组导航 + 实时搜索 + 快速上手 + 通用约定 + 错误码 + 分页规则 + 逐端点参数表与示例 + 12 个场景 + 变更记录。

两页都是**单文件、零外部依赖**（无 CDN、无框架、原生 HTML/CSS/ES2022），支持浅/深色与手机窄屏。

## AI 助手

页面右侧「AI 助手」是一个独立栏目：直接用自然语言问账单，不用记接口。默认模型是 DeepSeek V4.1 Flash；切过之后会记住（本机 + 服务端），下次打开还是上次选的。

它做三件事：

1. **知识库注入**：启动时把账单聚合成一份快照（月度收支、分类 Top、资产、预算、大额支出、习惯），
   拼进 system prompt，常见问题不用查库也能答；TTL 10 分钟，账单被改动后自动失效。
2. **工具调用**：模型自己决定调哪个工具——`overview` / `query_bills` / `stats_by_category` /
   `stats_trend` / `stats_daily` / `insights` / `budget` / `balance` / `list_books` /
   `upstream_usage` / `knowledge`。工具直连本地账单库，返回结构化 JSON；前端能看到每一步调用与命中条数。
3. **模型记忆**：用户在下拉里切过之后，选择会写进服务端 kv（`ai_last_model`），下次打开（换浏览器/设备也一样）优先用它，其次才是本机 localStorage 与出厂默认。
4. **用量看板**：读中转站 `GET /v1/usage`，显示余额、今日/累计消耗、每日曲线与各模型花费；
   本地另记一份 token 账（`ai_ledger`），不依赖上游也能看到自己用了多少。

配置（不填密钥时 AI 栏只展示数据、不回答）：

```bash
QIANJI_AI_BASE_URL=https://sub.svpai.net/v1   # 任意 OpenAI 兼容网关
QIANJI_AI_API_KEY=sk-...                       # 只存服务端，前端拿不到
QIANJI_AI_MODEL=deepseek-v4.1-flash            # 出厂默认；用户切过之后以用户选择为准
```

接口是 SSE：`POST /api/v1/ai/chat`，事件类型 `start / reasoning / delta / tool_call / tool_result / usage / done / error`，
方便自己接别的客户端。会话默认落 SQLite（`ai_message`），可列、可读、可删。

命令行也能用同一套能力（适合 Agent / 脚本）：

```bash
python -m qianji_api ai-usage                 # 我最近花了多少（中转站口径）
python -m qianji_api ai-knowledge --json      # 账单知识库，喂给别的模型
python -m qianji_api ai-chat "这个月异常支出有哪些"
```

## 离线模式

没有钱迹账号密码、或者只想先看看历史数据时，可以把本机客户端的库导进来：

```bash
python -m qianji_api import-local          # 自动找客户端 sqlite
# 或指定路径
python -m qianji_api import-local --path "C:\...\qianjiapp.db"
```

导入会同时读走**账本 / 资产 / 分类的名称**，所以仪表盘不会满屏 ID。
之后完全没登录也能查账单、看统计、导出、跑 digest；要最新数据再登录同步即可。

打开网页时登录卡片上会多一个「先看本地数据」：进去是**只读**的，
能看到全部账单和图表，但修改、同步、撤销都会被拦住，顶部有橙色提示条说明这是快照。
愿意用就点，不想暴露就设 `QIANJI_API_KEY` 或在网页上登录真账号——登录后这个入口不再出现。

> 读的是客户端**上次同步的快照**，不是实时数据。容器里默认没有这个文件，需要把目录挂进去再配 `QIANJI_CLIENT_DB`。

## 新增与删除

之前只做查询与修改，现在补齐了写入闭环：

**新增** `POST /api/v1/bills`（必填 money / cateid / assetid）

- 自动生成 19 位 ID，`status` 自动置 2 提交
- `?dry_run=true` 只预览，不写上游
- 批量：`POST /api/v1/bills/batch-create`（最多 200 条，逐条提交、失败单列）
- 分类必须属于目标账本——钱迹每个账本各有一套分类，同名但 ID 不同

**删除** `DELETE /api/v1/bills/{id}`

- 逆向确认：删除通道是 `bill/syncall` 里的 **`dellist`**，改 `status` 无效
- 批量：`POST /api/v1/bills/batch-delete`
- 删除会记审计，之后可用 `POST /api/v1/bills/{id}/restore` 从审计重建

网页顶部有「＋ 记一笔」，保存前弹确认预览，分类只列当前账本的。

## 预算

`GET /api/v1/budget?year=2026&month=12` 给出额度与实际支出的对比：

```json
{"total_budget": 3500, "total_used": 1576.62, "total_remaining": 1923.38,
 "total_used_pct": 45.0,
 "items": [{"book_id": 174…, "budget": 3500, "used": 1576.62,
            "remaining": 1923.38, "used_pct": 45.0, "status": "ok"}]}
```

`status` 三档：`ok` 正常、`near` ≥80%、`over` 已超支。
`GET /api/v1/budget/months` 列出设过预算的月份。

**数据来源**：上游 `budget/list` 的参数没能逆向出来（试过 bookid/type/typeinfo
的各种组合都是 `ec=9002`），但预算就在客户端库里。所以：

1. 把客户端库目录只读挂进容器（compose 里已配好）
2. 跑一次 `import-local`，预算会随账单一起导入

已用金额是**用本地账单实时算**的，实测与客户端显示一致
（小共享 2026-12：预算 3500，已用 1576.62）。

网页左侧有「预算」页，可以切换月份看历史。

## 资产负债与账本

**资产负债表** `/api/v1/balance` 按真实语义拆分，不再只是把余额相加：

- 按 `type` 区分资金账户（现金/微信/支付宝/银行卡）与信用账户（信用卡/花呗）
- 尊重 `incount`——用户可以从总资产里排除某个账户，旧算法无视这个字段
- 给出 `assets_total` / `debt_total` / `net_worth`，以及信用卡额度与使用率
- 资金账户余额为负时单列 `overdraft_total`，方便发现「记账不完整」

**当前账本**是全局上下文：切换后顶部显示当前账本标记，统计卡、趋势图、分析页全部跟随，
选择记在 localStorage，刷新不丢。API 侧的 `overview` / `trend` / `weekday` / `insights`
都支持 `book_id`。

## 性能

5 万条账单下的实测（本机 Docker，3 次取最快）：

| 接口 | 耗时 |
|---|---|
| 账单列表 / 翻页 | 20–40 ms |
| 统计总览 / 分类 / 趋势 | 170–270 ms |
| 导出 5 万条（csv/json/md） | 0.8–1.0 s |

聚合接口走精简查询（只取需要的列、不解析整条 raw JSON），比读全量快约 3 倍。

## 安全

- `data/qianji.db` 存着 `pwd_hash`（等价密码）与 `utoken`，**当凭据文件对待**，已加入 `.gitignore` 与 `.dockerignore`
- 默认只建议内网使用；需要对外暴露时设置 `QIANJI_API_KEY`，请求带 `X-API-Key` 或 `Authorization: Bearer <key>`
- 恢复备份属于危险操作，必须显式传 `confirm=true`，且恢复前会自动生成安全副本

## 测试

```bash
pip install pytest

# 离线单测（不联网、不碰真实账号）
python -m pytest tests/test_core.py tests/test_extended.py tests/test_version.py -q   # 47 项
python -m pytest tests/test_images_export.py -q                                      # 22 项：图片/导出/CLI 参数

# 登录流程端到端：假上游 + 空库 + 浏览器，全程不接触真实账号
python tests/test_login_flow.py
# CLI 端到端：假上游 + 真实 HTTP 调用
python tests/test_cli_flow.py
# 写入链路端到端：dry-run / 提交 / 撤销 / 审计 / 批量 + 浏览器编辑保存
python tests/test_modify_flow.py
# 离线模式端到端：合成客户端库 → 导入 → 仪表盘 → 只读拦截
python tests/test_offline_flow.py

# 前端交互断言（需要服务在跑，用系统 Chrome 无头）
npm i playwright-core
node tests/ui_check.js      # 主界面 67 项
node tests/ui_auth.js       # 登录门 16 项（需配合 mock_upstream.py）
```

`tests/mock_upstream.py` 是一个假钱迹服务器，只实现登录与拉取必需的端点，
用来验证登录流程而不动真实账号。测试账号固定为 `test@example.com` / `password`。

## 目录结构

```
qianji_api/
├── sign.py        签名算法
├── client.py      请求层（头、表单编码、错误码映射）
├── store.py       SQLite：凭据 / 账单缓存 / 水位 / 审计 / 备份
├── sync.py        服务端驱动分页同步
├── service.py     业务编排：登录续期、查询、统计、修改
├── analytics.py   聚合统计纯函数
├── images.py      账单图片：样式后缀、URL 构造、磁盘缓存、代理下载
├── importer.py    从本机客户端库导入历史账单（离线兜底）
├── server.py      FastAPI：v1 接口 + 页面
├── cli.py         命令行
└── static/        index.html（账单台）· api.html（文档站）
```

## 验证状态

| 项目 | 结果 |
|---|---|
| 离线单测 | 111 项（协议/补丁/时间/聚合/存储/审计/备份/版本/图片/导出/CLI/密钥通道/精简查询/离线 meta/资产负债表/账本维度/趋势窗口） |
| 登录流程端到端 | 15 项（假上游 + 空库） |
| 登录页浏览器断言 | 16 项 |
| CLI 端到端 | 31 项（真实 HTTP 调用） |
| **写入链路端到端** | **24 项**：dry-run 不落库、提交回读生效、`status=2` 校验、撤销、审计、批量、字段校验；其中 15 项是浏览器里真实点「编辑→预览→保存→撤销」 |
| **离线模式端到端** | **17 项**：空库仍要求登录、导入后仪表盘可用、写操作被拒、浏览器只读拦截 |
| 主界面浏览器断言 | 67 项 |
| 图片链路 | 240 / 640 / 原图三种尺寸实测可取，代理命中缓存，页面解码成功 |
| 访问密钥下的图片 | 浏览器实测：请求经 Cookie 通过鉴权（不再 401） |
| 导出截断提示 | `X-Total-Count` / `X-Result-Truncated` 与 md 内提示均验证 |
| 容器 | 用 GHCR 镜像 + 空数据卷跑通登录与全流程 |

## 免责声明

本项目是对个人使用的软件做互操作分析的结果，仅供个人备份与分析自己的数据。
请遵守软件许可协议与当地法律。上游接口随时可能变更，不保证长期可用。

## License

MIT







