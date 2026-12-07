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
| 账单查询 | 多条件筛选（时间/账本/类型/分类/资产/标签/关键词/金额区间）、排序、分页、字段裁剪 |
| 统计聚合 | 总览、月度、分类、资产、标签、每日、月度趋势、星期分布、记账洞察 |
| 账单修改 | 单笔 / 批量修改，**支持 dry-run 预览**，改错可**撤销** |
| 审计与备份 | 每次修改留 before/after 快照；每日自动备份，可从备份恢复 |
| 导出 | CSV 导出（带 BOM，Excel 直接打开） |
| 页面 | 账单台（三页）+ API 文档站 + Swagger |

不支持新建账单和删除账单——按需求只做查询与修改。

## 快速开始

### Docker（推荐）

```bash
git clone https://github.com/pscly/qianji-api.git
cd qianji-api
cp .env.example .env        # 填 QIANJI_EMAIL / QIANJI_PASSWORD 首次登录用
docker compose up -d --build
```

默认监听 `0.0.0.0:50011`。数据落在 `./data/qianji.db`。

### 本地运行

```bash
python -m venv .venv && .venv/Scripts/activate   # Windows
pip install -r requirements.txt

export QIANJI_EMAIL=you@example.com
export QIANJI_PASSWORD=your-password
python -m qianji_api login      # 登录一次，token 落库
python -m qianji_api serve      # 起服务
```

首次登录后服务会自己续期 token，之后不用再给密码。

### 访问

| 入口 | 用途 |
|---|---|
| `http://localhost:50011/` | 账单台 |
| `http://localhost:50011/api` | API 文档站 |
| `http://localhost:50011/docs` | Swagger UI |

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

## 接口一览

完整参数与示例见 `/api` 文档站。

```
GET    /api/v1/health              健康检查与登录态
GET    /api/v1/meta                账本/资产/分类/类型 + 名称映射
POST   /api/v1/sync                同步（?full=true 全量）
POST   /api/v1/auth/login          账号密码换 token

GET    /api/v1/bills               主查询（多条件+排序+分页+fields 裁剪）
GET    /api/v1/bills/latest        最新账单
GET    /api/v1/bills/{id}          账单详情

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

GET    /api/v1/books|assets|categories|tags

PATCH  /api/v1/bills/{id}          改单笔（?dry_run=true 预览）
POST   /api/v1/bills/batch         批量改（≤200 条）
POST   /api/v1/bills/{id}/undo     撤销上次修改
GET    /api/v1/audit               修改审计日志

GET    /api/v1/export/csv          导出 CSV
POST   /api/v1/raw/{ctrl}/{act}    透传任意上游接口

POST   /api/v1/backup              立即备份
GET    /api/v1/backup              备份列表
POST   /api/v1/backup/{name}/restore?confirm=true   从备份恢复
```

### 约定

- 成功 `{"ok": true, ...}`；失败 `{"ok": false, "error": "..."}`
- 账单 ID 是 19 位整数，**一律字符串**（按 JSON number 会丢精度）
- 金额为正数，方向由 `type` 决定：`0` 支出 / `1` 收入 / `2` 转账 / `3` 不计入
- 查询走本地缓存，超过 `300s` 自动增量同步；加 `refresh=true` 强制先同步

## 页面

**账单台** 左侧三页导航：

- **账单**：统计卡 + 6 月趋势 + 6 列筛选 + 筛选小结 + 表格 + 批量操作 + 详情抽屉 + 编辑预览
- **分析**：连续记账/日均/环比/最大单笔 + 异常支出提醒 + 分类占比 + 资产分布 + 星期分布 + 12 月趋势
- **操作历史**：审计记录分页，可跳详情

**API 文档站** `/api`：侧栏分组导航 + 实时搜索 + 快速上手 + 通用约定 + 错误码 + 分页规则 + 逐端点参数表与示例 + 12 个场景 + 变更记录。

两页都是**单文件、零外部依赖**（无 CDN、无框架、原生 HTML/CSS/ES2022），支持浅/深色与手机窄屏。

## 安全

- `data/qianji.db` 存着 `pwd_hash`（等价密码）与 `utoken`，**当凭据文件对待**，已加入 `.gitignore` 与 `.dockerignore`
- 默认只建议内网使用；需要对外暴露时设置 `QIANJI_API_KEY`，请求带 `X-API-Key` 或 `Authorization: Bearer <key>`
- 恢复备份属于危险操作，必须显式传 `confirm=true`，且恢复前会自动生成安全副本

## 测试

```bash
# 离线单测（不联网）
python -m pytest tests/test_core.py tests/test_extended.py -q     # 42 项

# 前端交互断言（需要服务在跑，用系统 Chrome 无头）
npm i playwright-core
node tests/ui_check.js                                            # 67 项
```

## 目录结构

```
qianji_api/
├── sign.py        签名算法
├── client.py      请求层（头、表单编码、错误码映射）
├── store.py       SQLite：凭据 / 账单缓存 / 水位 / 审计 / 备份
├── sync.py        服务端驱动分页同步
├── service.py     业务编排：登录续期、查询、统计、修改
├── analytics.py   聚合统计纯函数
├── importer.py    从本机客户端库导入历史账单（离线兜底）
├── server.py      FastAPI：v1 接口 + 页面
├── cli.py         命令行
└── static/        index.html（账单台）· api.html（文档站）
```

## 免责声明

本项目是对个人使用的软件做互操作分析的结果，仅供个人备份与分析自己的数据。
请遵守软件许可协议与当地法律。上游接口随时可能变更，不保证长期可用。

## License

MIT
