# 纸雕工坊 · 共边续切 / 连片取件 API

一张纸上切多件纸样，相邻两件的**共边只切一次**。本服务用 FastAPI + SQLite
管理实切进度，并给出**额外起刀次数最少**的续切顺序与每条刀线的方向；
当某件纸样因误切（外廓先于镂空切完）而脱落时，保留实切记录、指出受阻纸样并停发刀路。

部分工艺要**留着共边不切**，把相连纸样整片从板上取下、交后道分切。本服务另提供
**连片取件 API**：沿未切共边识别连片组，只受理“落库时仍可取且尚未取走”的整片登记，
取件后续切自动跳过移交共边，对这些线的实切上报一律退回。

- 交互式文档 / 在线试发请求：`http://localhost:8000/docs`
- 可视化演示页：`http://localhost:8000/demo`
- 健康检查：`GET /health`

---

## 1. Docker Compose 启动

```bash
docker compose up --build
# 或旧版：docker-compose up --build
```

启动后：

| 入口 | 地址 |
| --- | --- |
| Swagger UI（演示 / 试请求） | http://localhost:8000/docs |
| 可视化演示页 | http://localhost:8000/demo |
| 健康检查 | http://localhost:8000/health |
| OpenAPI Schema | http://localhost:8000/openapi.json |

SQLite 数据库放在命名卷 `papercut-data` 的 `/data/cutting.db`，容器重启实切进度不丢。

停止并清掉演示数据卷：

```bash
docker compose down          # 保留数据
docker compose down -v       # 删除 SQLite 卷，恢复全新演示稿
```

### 本地裸跑（不用 Docker）

```bash
python3 -m pip install -r requirements.txt
DB_PATH=./data/cutting.db python3 -m uvicorn app.main:app --reload --port 8000
```

跑测试与实测脚本：

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest
python3 scripts/smoke_test.py                 # 默认打 http://127.0.0.1:8000
BASE_URL=http://127.0.0.1:8013 python3 scripts/smoke_test.py
```

---

## 2. 在 /docs 演示两个关键场景

服务首次启动会自动写入内置演示图稿（9 条刀线 ≤ 14，甲乙两件共用刀线 `L2`）：

```
        1 ──L1── 2 ──L5── 5
        │        │        │
       L4       L2 共边   L6
        │        │        │
        4 ──L3── 3 ──L7── 6
```

- 甲件 `A`：外廓 `L1 L2 L3 L4`，镂空 `L8`（端点 7–8）
- 乙件 `B`：外廓 `L2 L5 L6 L7`，镂空 `L9`（端点 9–10）
- `L2(2-3)` 是共边，全局只有一条刀线，只切一次。

### 场景一：共边续切（含同线重报）

在 `/docs` 的 **演示场景** 分组调用：

- `POST /api/demo/shared-edge`（或浏览器直接开 `GET /api/demo/shared-edge`）

脚本会自动：重置 → 上报 `L8 收刀端8`（先切甲镂空）→ `L4 收刀端1` →
`L1 收刀端2`（刀尖停在 2）→ **重报 `L1 收刀端1`**。

可观察到：

- 重报响应 `"duplicate": true`、`"endpoint_conflict": true`，但
  `"current_tip": 2` —— **同线重报刀尖位置不变**；
- `plan.extra_starts = 2`，`L2` 在续切顺序中只出现 1 次；
- 第一步 `L2: 2 → 3` 与刀尖重合，`start_required=false`（接切，不计起刀）。

也可在 `POST /api/reports` 的 **Request body examples** 下拉里选
「正常上报 / 接切上报 / 同线重报」亲手重放，然后调 `GET /api/plan`。

### 场景二：误切 → 脱落受阻、停发刀路

调用 `POST /api/demo/miscut`（或 `GET /api/demo/miscut`）。

脚本不切镂空 `L8`，直接沿 `1→2→3→4→1` 连续切完甲件外廓 `L1–L4`：

- 最后一刀 `L4` 的响应里 `new_blocked_pieces=[{"piece_id":"A", ...}]`；
- `plan.blocked=true`，`blocked_pieces` 指出甲件及缺失镂空 `L8`；
- `plan.steps=[]`、`toolpath_issued=false` —— **停发刀路**；
- `GET /api/state` 仍可看到全部 4 条 `report_events` 与 `cut_lines`
  —— **实切记录保留在 SQLite，不回滚**；
- `POST /api/reset`（body `{}`）清空实切进度后可重新演示。

---

## 2.5 连片取件（留共边、整片取下交后道分切）

### 适用图稿（不满足时取件接口返回 422）

1. **件号唯一**：每件纸样件号不重复；
2. **外廓线最多两件共用**：一条刀线被 ≥3 件同时列为外廓则不受理；
3. **镂空线与外廓线分开**：同一条刀线不能既当外廓又当镂空。

### 连片组与“可取”判定

- 只把**被两件共用、且当前还没切**的外廓线当作连通边，沿这些未切共边找相连纸样；
- 一个连片组**至少连着两件**（单件不成连片）；
- 组内满足以下全部条件才列为可取：
  - 各件**镂空线全部切完**；
  - 各件**独有的外廓线全部切断**（外廓线减去组内未切共边）；
  - 组成员均**尚未被取走**；
- 组内那些仍未切的共边即随整片**移交后道分切的刀线（handed lines）**。

### 接口

| 方法 & 路径 | 作用 |
| --- | --- |
| `GET /api/pickups/candidates` | 列出沿未切共边相连的连片组、移交线与当前可取性 |
| `POST /api/pickups` | 登记连片取件：`artwork_id` + 这一组的全部 `piece_ids` |
| `GET /api/pickups` | 取件进度：已取走的件、移交后道分切的线、登记时间 |

登记请求示例：

```json
POST /api/pickups
{"artwork_id": "default", "piece_ids": ["A", "B"]}
```

### 关键业务规则

- **只受理整片**：`piece_ids` 必须与某个可取连片组的成员**完全一致**。
  共边先被切开导致连片拆散、只报组内部分件、组内还有线没切完、或组内件已取走，
  一律 `409` 退回，`details.requested_piece_ids` 带回**原清单**，且不写任何取件记录。
- **取件先落库，续切跳过移交线**：登记成功后 `GET /api/plan` 不再排这些未切共边
  （响应里 `excluded_lines` / `handed_over_lines` 标出），原始实切记录与刀尖原样保留。
- **移交线实切上报退回**：对已移交共边调用 `POST /api/reports` 返回 `409`
  （`code=line_handed_over`），不落库、不动刀尖。
- **进度可查**：`GET /api/pickups` 与 `GET /api/state` 都列出已取件号与移交线，
  纸样状态带 `picked_up` 标记；实切记录、上报事件、刀尖不受取件影响。
- **持久化与清理**：取件登记保存在 SQLite `pickups` 表，**进程重启后保留**；
  `POST /api/reset` 清空实切时一并清除，**同号换稿**（重新提交相同图稿号）也会清除
  该稿全部取件登记。

### 在 /docs 演示

- `POST /api/demo/pickup`（或 GET 同名路径）：自动把两件镂空 `L8/L9` 与独有外廓
  `L1/L3/L4`、`L5/L6/L7` 全切完、**共边 `L2` 不切**，登记 `A+B` 整片取下，
  并演示对 `L2` 的实切上报被 409 退回、续切方案跳过 `L2`；
- `POST /api/demo/pickup-broken`：把共边 `L2` 也切开后再登记，返回 409 并退回原清单。

---

## 3. API 速览

规范路径以 `/api` 开头，同时注册了 `/plan`、`/resume`、`/report`、`/status`
等常见别名（完整列表见 `/openapi.json`，别名默认不在 Swagger 重复展示）。

| 方法 & 路径 | 作用 |
| --- | --- |
| `POST /api/artworks` | 提交/替换当前图稿（>14 条刀线返回 422） |
| `PUT/POST /api/artworks/{id}` | 按指定 ID 提交图稿 |
| `GET /api/artworks/current` | 当前图稿与共边识别结果 |
| `GET /api/artworks/{id}` / `GET /api/artworks` | 查询图稿 / 列表 |
| `POST /api/reports` | 上报一条实切：`line_id` + `retract_end`（收刀端） |
| `GET /api/plan` | 读 SQLite 实切进度，返回最优续切顺序与方向 |
| `POST /api/plan` | 空体=读库；带 `artwork/lines` 与 `reports/cut_lines/current_tip` 可无状态试算 |
| `GET /api/state` | 实切记录、上报事件、刀尖、各件状态、闭锁记录、取件登记 |
| `POST /api/reset` | 清空当前（或指定）图稿的实切进度、闭锁与取件登记 |
| `GET /api/pickups/candidates` | 连片组查询：沿未切共边相连的组、移交线与可取性 |
| `POST /api/pickups` | 连片取件登记（图稿号 + 整组件号），失败 409 退回原清单 |
| `GET /api/pickups` | 取件进度：已取件号、移交后道分切的共边线 |
| `POST/GET /api/demo/shared-edge` | 一键共边续切演示 |
| `POST/GET /api/demo/miscut` | 一键误切受阻演示 |
| `POST/GET /api/demo/pickup` | 一键连片取件演示（留 L2 共边） |
| `POST/GET /api/demo/pickup-broken` | 一键“共边切开拆散连片、登记退回”演示 |

### 图稿提交格式（字段名兼容多种常见写法）

```json
{
  "id": "demo",
  "name": "双件共边",
  "lines": [
    {"id": "L1", "endpoints": [1, 2]},
    {"id": "L2", "endpoints": [2, 3]}
  ],
  "pieces": [
    {"id": "A", "name": "甲件",
     "outer_lines": ["L1", "L2"],
     "hole_lines": []}
  ]
}
```

兼容别名：刀线 `lines / knife_lines / cuts / 刀线`；端点
`endpoints / ends / points / [a,b] / 端点`；外廓
`outer_lines / outer / outline / contour / 外廓线`；镂空
`hole_lines / holes / hollow_lines / inner_lines / 镂空线` 等。
线号/端点编号整数或字符串均可（`1` 与 `"1"` 视为同一编号点）。

### 上报

```json
POST /api/reports
{"line_id": "L2", "retract_end": 3}
```

收刀端必须是该线两个端点之一，否则 `422`。同线重报返回 `duplicate=true`，
只追加审计事件、递增 `report_count`，**不更新刀尖**。

### 续切方案（关键字段）

```json
{
  "blocked": false,
  "status": "ok",
  "current_tip": 2,
  "extra_starts": 2,
  "start_count": 2,
  "order": ["L2", "L9", "L3", "L7", "L6", "L5"],
  "directions": {"L2": [2, 3], "L9": [10, 9]},
  "steps": [
    {"order": 1, "line_id": "L2", "start": 2, "end": 3,
     "direction": [2, 3], "start_required": false, "continuous": true}
  ]
}
```

- `extra_starts`（同义字段 `start_count / starts / min_extra_starts`）：
  本续切方案需要的起刀次数。未动刀时首刀恒计 1；当前刀尖等于下一步起点时
  `start_required=false`（接切，不计起刀），否则计 1。
- `directions[line_id]=[起刀端, 收刀端]`；每个 step 同时给 `from/to`、
  `retract_end` 等别名字段。
- 受阻时：`blocked=true`、`blocked_pieces=[...]`、`steps=[]`、
  `toolpath_issued=false`。

---

## 4. 规划算法（为什么次数最少）

`app/planner.py` 使用子集动态规划求**精确最优解**，不是贪心：

- 状态 `dp[mask][v]`：已切集合为 `mask`、刀尖位于端点 `v` 时的最少起刀次数；
- 转移：加入一条未切刀线 `i`，任选两个方向之一；若该方向起点等于当前刀尖，
  代价 `0`（接切），否则代价 `1`；
- 工艺约束：若这一刀会让某件外廓集合第一次变完整（纸样脱落），则该件所有
  镂空线必须已经在之前切完；允许先切部分外廓；
- `n ≤ 14`，状态上界 `2^14 × 29`，用 `bytearray/array` 紧凑存储，
  最坏随机图实测约 3 秒内出结果；常规图毫秒级；
- 沿 parent 指针回溯一条最优顺序与方向，并逐 step 重算
  `start_required`，保证返回的次数与步骤严格自洽。

共边是全局唯一刀线，被两件同时列为外廓也只切一次，因此规划与实切集合中
都只出现一次。若该共边已随连片取件移交后道分切，规划器通过 `excluded_keys`
把它视同“本机不再处理”：不排入剩余刀路、不计入剩余线，但也不改动实切集合与刀尖，
响应以 `excluded_lines` / `handed_over_lines` 标出这些线。

### 受阻判定与闭锁

- 当前状态下，任一件满足 `外廓全部已切 && 存在未切镂空` 即
  “已脱落但镂空没切完”；
- 造成该状态的上报会把受阻纸样写入 SQLite `blocks` 表**闭锁**
  （之后即使补报镂空，闭锁与提示仍保留，因为物理脱落已经发生），
  直到 `POST /api/reset` 或删除 Compose 数据卷；
- 所有原始上报保存在 `report_events`（含重报事件与 tip 前后值），
  首报收刀端保存在 `line_cuts`。

---

## 5. 目录结构

```
workspace/
├── app/
│   ├── main.py       # FastAPI 实例、/、/health、/demo 页面
│   ├── routes.py     # HTTP 路由 + 路径别名 + Swagger 示例
│   ├── service.py    # 用例编排 / 无状态试算 / 上报 / 连片取件
│   ├── artwork.py    # 宽容解析、校验（14 上限）、领域模型
│   ├── pickup.py     # 连片取件：适用校验、未切共边连通分量、可取判定
│   ├── planner.py    # 最少起刀子集 DP + 受阻停发 + 移交线跳过
│   ├── status.py     # 纸样状态 / 脱落判定
│   ├── db.py         # SQLite 表结构与读写（含 pickups 取件登记表）
│   └── seed.py       # 内置演示图稿与四个演示脚本
├── tests/            # pytest：优化器 + HTTP + 连片取件（39 用例）
├── scripts/smoke_test.py
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── pytest.ini
```

---

## 6. 交付前验证结果

已在交付环境实际执行（非仅静态检查）：

1. `python3 -m pytest`：**39 passed**（优化器 10 + HTTP 12 + 连片取件 17），覆盖
   共边欧拉链、接切 0 起刀、分离刀线、镂空先于外廓合龙、受阻空刀路、
   同线重报刀尖不变、14 条上限、SQLite 跨请求持久化，以及连片取件的适用图稿校验、
   可取判定、共边切开拆散退回、移交线 409 拒收、续切跳过、重启保留、reset/换稿清除等。
2. 用 uvicorn 真实起服务后运行 `scripts/smoke_test.py`：
   **30 项关键请求断言全部通过**（内置稿、共边演示、重报、误切闭锁、
   记录保留、422 上限、无状态直算，以及连片取件登记、移交线拒收、取件进度、
   重复登记冲突、拆散退回、两个取件演示端点）。
3. **重启进程 + 同一个 SQLite 文件**后：取件登记（已取件 `A/B`、移交线 `L2`）仍在，
   `/api/plan` 继续跳过 `L2`、实切 8 条记录与刀尖 `3` 保留；`POST /api/reset` 后
   取件登记与实切一并清除（删除计数含 `pickups`）；同号换稿同样清除取件登记。
4. 三件串联连片（`A-B-C`，两条未切共边）端到端实测：部分件登记 409 退回原清单、
   整组登记成功、两条移交线的实切上报均 409。
5. `GET /docs`、`/openapi.json`、`/demo` 均实测 `200`；OpenAPI 含「连片取件」标签与
   4 个取件相关路径；`docker-compose.yml` 通过 YAML 解析检查。

## 7. 已知限制 / 未在本环境完成项

- 交付沙箱内**没有 Docker CLI / daemon**，因此 `docker compose build/up`
  未能在该沙箱实跑；Dockerfile 基于官方 `python:3.11-slim`，启动命令与
  已实测的 uvicorn 命令一致，依赖已在同版本 Python 3.11 环境实测安装/通过。
  首次在目标机运行 `docker compose up --build` 即为真正的容器验证。
  （新增的 `pickups` 表由 `CREATE TABLE IF NOT EXISTS` 自动建表，旧数据卷升级无需迁移。）
- 暂无鉴权 / 多租户；定位为工坊内网单机工具。支持多图稿记录，但
  “当前图稿”指针全局唯一（也可在请求中带 `artwork_id` 操作指定稿）。
- 端点只有编号、不含几何坐标，因此不做几何相交/共边自动发现；共边通过
  “多件引用同一条全局线号”表达（内置稿与提交格式均如此）。
- 受阻采用**闭锁**策略（物理脱落后补报镂空不自动解锁），需 reset / 换板；
  若业务希望“补报齐镂空即恢复”，可把 `planner` 中合并 `blocks` 的闭锁
  改为仅用 `current_blockers`。
- 连片取件的“跳过移交线”作用于读库的续切方案（`GET /api/plan` 与空体
  `POST /api/plan`）；请求体内联图稿的无状态直算不读取件登记，不跳过任何刀线。
