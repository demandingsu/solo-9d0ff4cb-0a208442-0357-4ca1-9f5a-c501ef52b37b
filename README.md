# 暗房灰点复核服务（FastAPI + SQLite + Docker Compose）

擦过扫描玻璃之后，暗房师傅需要判断**底片上哪些格还可能有灰**。本服务把题目
建成一个精确的约束求解问题：输入方格尺寸、每次扫到的全部灰点坐标、扫图的
擦前/擦后标记与转角（0/90/180/270° 顺时针）以及一次玻璃擦拭的格子集合；
在**符合全部扫图且原始灰粒数最少**的布置中，按底片 0° 坐标输出：

- `certain_film_cells`：所有最优布置都必须有底片灰的格（**确定有灰**）；
- `possible_film_cells`：存在某个最优布置含底片灰、但并非所有最优布置都含
  （**仍可能有灰**）；
- 另附 `clean_film_cells`：所有最优布置中底片均无灰的格（仅作完整对照）。

矛盾扫图返回 `409 SCAN_CONTRADICTION`，**不写入数据库**，并在响应中带回
`preserved_review`（上一次成功结论快照）；擦拭记录与既有结论原样保留。

---

## 1. 快速启动

### 方式 A：Docker Compose（交付要求的方式）

```bash
# 在仓库根目录（本文件所在目录）
docker compose up --build
# 服务启动后：
#   交互文档： http://localhost:8000/docs      （Swagger UI，可直接 Try it out）
#   ReDoc：    http://localhost:8000/redoc
#   健康检查： http://localhost:8000/health
#   首页导航： http://localhost:8000/
```

- 容器内监听 `8000`，宿主机映射 `8000:8000`；
- SQLite 位于容器内 `/data/darkroom.db`，由命名卷 `darkroom-data` 持久化，
  容器重建后扫图、擦拭记录与结论快照仍在；
- 镜像内置 `HEALTHCHECK`（用 python 访问 `/health`，不依赖 curl）。

容器起来后也可以直接在容器内跑核心自测（脚本已拷入镜像）：

```bash
docker compose exec darkroom-review python scripts/self_test.py
# 对容器内服务跑 HTTP 端到端断言（脚本默认访问 127.0.0.1:8000）
docker compose exec darkroom-review python scripts/demo_flow.py
```

### 方式 B：本地直接运行（开发/自测）

```bash
pip install -r requirements.txt
# 可选：export DARKROOM_DB=/tmp/darkroom.db   # 默认 ./data/darkroom.db
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 从 /docs 演示的最短路径

1. 打开 `http://localhost:8000/docs`；
2. 找到 **`POST /api/demo/seed`** → Try it out → Execute：内置的 6×6 格、
   5 张扫图 + 一次擦拭场景会写入 `demo` 案件并直接返回结论
   （确定 3 格、可能 4 格、最少 10 粒）；
3. 再调用 **`GET /api/cases/demo/review`** 或 **`GET /api/demo`** 查看；
4. 想手工体验完整载荷：先 `GET /api/examples/demo` 复制请求体，粘到
   **`POST /api/analyze`**（无状态、不写库）执行；
5. 命令行可跑 `python scripts/demo_flow.py`，自动完成“几何→擦拭→5 张
   扫图（含一张迟到的擦前 270° 图）→矛盾图退回→原结论保留→整案提交”
   全流程断言。

---

## 2. 坐标与物理模型（实现约定）

题目没有显式给出网格总尺寸与旋转中心，接口把这些做成**显式、可配置、默认
自洽**的约定，并在 `/docs` 与响应中回显，避免歧义：

- 点坐标 `(x, y)` 与 `cell_size` 同单位；格 `(i,j)` 为半开区间
  `[i·s,(i+1)·s) × [j·s,(j+1)·s)`，格号 = `floor(x/s), floor(y/s)`
  （负坐标同样成立）。
- `y_axis="down"`（默认）：扫描仪图像坐标，x 向右、y 向下，“顺时针”按肉眼
  所见。90° 顺时针对向量的变换为 `(dx,dy) → (-dy,dx)`。
  `y_axis="up"` 为数学坐标（y 向上），变换为 `(dx,dy) → (dy,-dx)`。
- 旋转中心 `center=[cx,cy]` 与点同单位；若不给 `center` 但给了
  `grid_cols/grid_rows`，中心取 `(cols·s/2, rows·s/2)`；都不给则取
  原点 `(0,0)`（即坐标已相对扫描中心给出）。
- `point_unit="cells"` 时输入数值本身就是格号（内部跨度 scale=1）。
- 对底片格做旋转时，取其 0° 格心连续旋转后再量化；90° 倍数下与整数格
  旋转置换严格一致（例如 6×6、中心 (30,30)、y-down：
  `R90(i,j)=(5-j,i)`、`R180=(5-i,5-j)`、`R270=(j,5-i)`）。

物理规则如何进入求解：

1. **擦前 0° 首扫**是底片坐标基准（`phase="pre", rotation=0`，点数 ≤ 12，
   接口强制校验）。0° 时底片格与玻璃格同号；首扫观测格集合 `B` 就是底片
   坐标域——任何原始灰粒在首扫中都可见，所以候选灰粒的“原格”必在 `B`
   中，`|B| ≤ 12`。
2. 每个首扫格 `h` 最多产生两个候选灰粒：
   - `F_h`（底片灰）：在第 k 张图投影到 `R_{θ_k}(h)`，**随片转**；
   - `G_h`（玻璃灰）：在每张图都停在玻璃格 `h`，**不动**；但若
     `phase="post"` 且 `h ∈ 擦拭格集合 W`，该候选在这张擦后图中不可见
     （擦过的玻璃格擦后无玻璃灰）。
3. **同格只显一点**：每张扫图按“观测格集合”约束；同一扫图内两个点量化
   到同一格会被输入校验拒绝（`DUPLICATE_CELL_IN_SCAN`）。
4. 候选若会在某张图投影到一个**未被报告的格**，就意味着出现了“没扫到的
   灰点”，该候选直接判为不可行。
5. 一致性 = 所选候选在每张图的投影格并集**恰好等于**该图全部观测格。
   每个观测 `(扫图 k, 格 c)` 是一条必须被至少一个候选覆盖的子句；候选
   用 Python 大整数位集表示它覆盖的全部子句。
6. **迟到的擦前图照常计入**：是否擦前只看扫图的 `phase` 字段，与提交顺序
   无关。状态化接口按接收顺序给 `seq`，但求解时所有已接受扫图一视同仁。
7. **最少粒数** = 最少候选数（每个候选=一颗原始灰粒；同格同类型不会放
   两颗，因为它们轨迹完全相同，最小解必冗余）。这是一个 ≤24 个候选
   （`2×|B|`）的最小集合覆盖问题，用 MRV 分支限界 + 装填下界精确求解，
   并以贪心解作初始上界；不存在近似误差。

### “确定 / 可能”的严格判定

设全局最优粒数为 `B*`。对每个底片格 `h` 唯一对应候选 `F_h`：

- 强制排除 `F_h` 再求最小覆盖：若不可行或粒数 `> B*`，则**每个**最优
  布置都含 `F_h` → `certain`；
- 强制包含 `F_h` 再求最小覆盖：若粒数恰为 `B*`，则存在最优布置含它
  → 未被强制时归入 `possible`；
- 否则该格只在非最小布置中可能有灰 → `clean`。

这等价于在“全部最优布置”上取交/并，且无需枚举指数级最优解。

### 矛盾处理

- 若某观测子句没有任何可行候选能覆盖（典型：多出一个旋转轨迹和固定玻璃
  轨迹都到不了的格），或约束下无覆盖，求解器返回结构化 `conflicts`
  （第几张图、phase、rotation、格号、原因、中文说明）。
- 无状态 `/api/analyze` 直接回 `409`；状态化追加扫图/擦拭时**先在
  `BEGIN IMMEDIATE` 写事务内对“当前生效资料 + 新记录”整体求解，通过后
  才与结论快照在同一事务写 SQLite**，所以矛盾扫图不会落库，上一条成功
  结论快照随错误响应返回，`GET /api/cases/{id}/review` 仍得到原结论。
  矛盾擦拭同理（先校验后写，旧擦拭不被破坏）。跨进程并发时，后生效的
  提交在拿到写锁后重新读取先生效者的资料再复核，因此“两笔可共存则都
  入库、互斥则退回后笔”的规则在多进程下同样成立。

---

## 3. API 一览

所有接口均由 FastAPI 自动生成 OpenAPI（`/openapi.json`）与 Swagger
（`/docs`）。错误统一为 `{"detail": {"code": ..., "message": ..., ...}}`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health`、`/healthz` | 健康检查（含 DB 路径） |
| GET | `/` | 中文导航页 |
| GET | `/docs`、`/redoc` | Swagger / ReDoc |
| GET | `/api/examples/demo` | 内置完整演示请求体 |
| GET | `/api/examples/demo/expected` | 演示的期望结论 |
| POST | `/api/demo/seed` | 一键把演示场景写入 `demo` 案件并返回结论 |
| GET | `/api/demo` | 演示载荷 + 期望 + demo 案件当前结论 |
| POST | `/api/analyze` | **无状态复核**（别名 `/api/solve`、`/api/review/analyze`、`/analyze`） |
| POST | `/api/review` | 整案提交到 `default` 案件并写 SQLite（矛盾不覆盖旧案；别名 `/review`） |
| GET | `/api/review` | 读 `default` 当前结论（别名 `/review`） |
| POST/GET | `/api/scans` | 向 `default` 追加扫图 / 列扫图（别名 `/scans`） |
| POST/GET | `/api/wipe` | 记录/读取 `default` 的一次擦拭（别名 `/wipe`） |
| GET | `/api/cases` | 全部案件摘要 |
| PUT/GET/DELETE | `/api/cases/{case_id}` | 初始化几何 / 摘要 / 删除案件 |
| POST/GET | `/api/cases/{case_id}/wipe` | 案件级擦拭记录 / 读取 |
| POST/GET | `/api/cases/{case_id}/scans` | 案件级追加 / 列出扫图 |
| GET | `/api/cases/{case_id}/review` | 案件当前复核结论 |
| GET | `/api/cases/{case_id}/snapshots` | 结论快照历史 |

### 请求体示例（`POST /api/analyze`）

```json
{
  "cell_size": 10.0,
  "point_unit": "units",
  "y_axis": "down",
  "center": [30.0, 30.0],
  "grid_cols": 6,
  "grid_rows": 6,
  "wipe": { "cells": [[0, 5], [0, 4], [0, 3]], "note": "左侧擦拭条" },
  "scans": [
    { "label": "S1 首扫(擦前0°)", "phase": "pre", "rotation": 0,
      "points": [[15,15],[45,25],[25,45],[55,55],[35,35],[5,55],
                 [5,15],[45,5],[55,45],[15,55]] },
    { "label": "S2 擦后90°", "phase": "post", "rotation": 90,
      "points": [[45,15],[35,45],[15,25],[55,55],[35,35],
                 [5,15],[45,5],[55,45],[15,55]] }
  ]
}
```

输入别名兼容：扫图点支持 `points` / `coords` / `coordinates`；擦拭格支持
`wipe.cells` / `wipe.wiped_cells` / `wipe.wipe_cells` / `wipe.points`
（坐标量化）以及顶层 `wiped_cells` / `wipe_cells`。

### 内置演示的真实返回（节选）

```json
{
  "feasible": true,
  "minimum_particle_count": 10,
  "baseline_cell_count": 10,
  "candidate_count": 14,
  "clause_count": 47,
  "certain_film_cells": [[1, 1], [2, 4], [4, 2]],
  "possible_film_cells": [[0, 1], [1, 5], [4, 0], [5, 4]],
  "clean_film_cells": [[0, 5], [3, 3], [5, 5]],
  "certain_film_coordinates": [[15.0, 15.0], [25.0, 45.0], [45.0, 25.0]],
  "possible_film_coordinates": [[5.0, 15.0], [15.0, 55.0], [45.0, 5.0], [55.0, 45.0]],
  "wiped_glass_cells": [[0, 3], [0, 4], [0, 5]]
}
```

演示场景的设计意图：`(1,1)/(4,2)/(2,4)` 三颗底片灰在 0/90/180/270 下
轨迹唯一，被锁定为确定；`(5,5)/(3,3)` 是不擦的固定玻璃灰，`(0,5)` 是
被擦条覆盖的玻璃灰；闭环轨道 Q=`{(0,1),(4,0),(5,4),(1,5)}` 对 90°
自转闭合且与其他轨迹不相交，每张图都出现完整 Q 四格，因此 Q 作为
“整组玻璃灰”或“整组底片灰”各给出一个 10 粒最优布置——Q 四格正是
“仍可能有灰”。另含一张迟到的擦前 270° 图 S4，以及一张矛盾复扫 S6
（多出无法解释的 `(0,0)` 格）用于演示退回。

---

## 4. SQLite 记录结构与并发/事务保证

`app/db.py` 使用标准库 `sqlite3`（WAL、外键开启、忙等 30s、
`synchronous=FULL`）。**同机可能有多个服务进程共用同一个 SQLite 文件**，
进程内的 `threading.RLock` 无法跨进程互斥，因此并发正确性以 SQLite 自身的
事务锁为准（RLock 仅用于减少同进程内的锁竞争与无谓重试）：

- **显式事务边界**：连接以 `isolation_level=None`（autocommit）打开，
  模块不再隐式开事务；仓储函数**不再各自 `commit()`**，事务由
  `db.write_tx()` / `db.read_tx()` 两个上下文管理器统一控制。
- **写事务 `BEGIN IMMEDIATE`**：进入事务即获取 RESERVED 写锁，
  “读取当前生效的案件资料 → 按生效资料整体复核 → 写库”整段对其他进程
  互斥。后到的写事务在锁处等待，拿到锁后**重新读取**最新资料再复核——
  每笔提交都按**生效时**的案件资料复核：
  - 两笔上报能被同一套灰粒布置同时解释 → 都入库（各占一个唯一 `seq`）；
  - 不存在同时解释两笔的布置 → 先生效者保留，后生效者按原规则返回
    `409 SCAN_CONTRADICTION` 并整体回滚，响应仍带 `preserved_review`。
  锁等待由 `busy_timeout=30s` 消化，极端竞争下服务层另有有限次重读重试，
  最终失败返回 `503 DB_BUSY` 而不是脏写或 500。
- **原子写入**：一次写入涉及的 `cases`（几何）、`scans`（扫图）、
  `wipes`（擦拭）、`review_snapshots`（结论快照）在**同一个事务**里
  一起 `COMMIT`；写到一半出错或进程停机（未提交事务随进程死亡自动
  回滚），旧一整套资料原样保留，不会留下“新扫图 + 旧快照”的半成品。
- **快照一致读**：读路径在单个 deferred 事务（`db.read_tx()`）内完成
  全部 `SELECT`；事务的读快照在第一条 SELECT 时建立，整次查询读的是
  同一份已生效资料，不会读到并发写入的中间状态。

表结构（保持不变）：

- `cases(case_id PK, cell_size, point_unit, y_axis, center_json,
  grid_cols, grid_rows, created_at, updated_at)`：一个复核案件一套方格
  几何；已有扫图后禁止改几何（`CASE_LOCKED`），需 `DELETE` 重建。
- `wipes(case_id PK→cases, cells_json, raw_json, note, created_at,
  updated_at)`：每案件**唯一一次**擦拭（upsert；矛盾时不进入写入）。
- `scans(id PK, case_id FK, seq, phase, rotation, label, client_id,
  points_json, cells_json, created_at, UNIQUE(case_id,seq))`：扫图原始
  点坐标与量化格同时留档，`seq` 即接收顺序；`UNIQUE(case_id,seq)` 是
  跨进程 seq 分配的最后一道防线。
- `review_snapshots(id PK, case_id FK, created_at, payload_json)`：每次
  成功变更在同一事务内追加一条结论快照；矛盾退回不产生快照，错误响应中的
  `preserved_review` 即最新快照。

环境变量 `DARKROOM_DB` 可改数据库路径（Compose 中为
`/data/darkroom.db`）。

---

## 5. 目录结构

```
/workspace
├── app/
│   ├── geometry.py    # 方格量化、中心、顺时针旋转（down/up 两种轴向）
│   ├── solver.py      # 候选轨迹、子句位集、最小集合覆盖 B&B、确定/可能判定
│   ├── schemas.py     # Pydantic 请求/响应模型与别名
│   ├── db.py          # SQLite 连接、显式 write_tx/read_tx 事务与仓储函数
│   ├── service.py     # 归一化、场景构建、求解编排、跨进程事务入库与序列化
│   ├── errors.py      # ApiError / InputError(422) / ConflictError(409)
│   ├── example.py     # 内置演示场景与期望结论
│   └── main.py        # FastAPI 路由、异常处理、/docs 元信息、首页
├── tests/test_api.py  # 12 个 TestClient 端到端测试（临时 SQLite）
├── tests/test_concurrency.py  # 7 个多进程并发/原子回滚/快照读回归测试
├── scripts/
│   ├── self_test.py   # 纯核心自测：268 项断言 + 240 组暴力枚举交叉核对
│   ├── demo_flow.py   # 对运行中服务的 28 项 HTTP 端到端断言
│   ├── concurrency_flow.py  # 单服务并发上报/矛盾退回/查询一致性（16 项 HTTP 断言）
│   ├── two_process_flow.py  # 两个服务进程共用同一 SQLite 的跨进程互斥（9 项断言）
│   └── run_checks.sh  # 交付前一键核对
├── Dockerfile         # python:3.11-slim + 锁定版本依赖 + healthcheck
├── docker-compose.yml# 单服务 + 命名卷 + 端口 8000
├── requirements.txt / requirements-dev.txt
├── pytest.ini / conftest.py / .dockerignore / .gitignore
└── README.md
```

---

## 6. 实测结果（本交付环境真实执行）

执行环境：Debian 12 容器、Python 3.11.2、x86_64；依赖装在用户态目录
（fastapi 0.165.2 / uvicorn 0.56.0 / pydantic 2.14.4 / httpx 0.29.0 /
pytest 9.2.0，与 `requirements.txt` 锁定一致）。本环境无 Docker daemon，
容器相关只能做静态校验（见第 7 节），并发/事务用**真实多进程 + 真实
uvicorn HTTP** 实测。

### 6.1 修复前的缺陷复现（修复后同样脚本转为通过）

- **跨进程互斥失效**：两个独立进程同时向一个不存在的案件追加首扫，
  旧实现下其中一个稳定抛 `sqlite3.IntegrityError: UNIQUE constraint
  failed: cases.case_id`（HTTP 500、上报丢失）；已存在案件并发追加时
  还可能各自按旧资料复核后双双落库。根因是 `threading.RLock` 只在
  单进程内有效，而多个服务进程各自有一把锁。
- **写入非原子**：整案提交在第 3 张扫图写入后注入异常，旧实现留下
  `scans=3` 的半成品（几何/部分扫图已各自 `commit`，快照没写成），
  即“新扫图 + 旧快照”的撕裂状态。

### 6.2 修复后核对结果（全部真实执行）

1. **核心自测** `python3 scripts/self_test.py`：
   `SELF-TEST RESULT: 268 passed, 0 failed / ALL KEY FUNCTION TESTS PASSED`。
   覆盖：旋转映射 6 项；内置演示结论；纯确定性子场景（min=6，确定
   A/B/C、possible 空）；5×5 中心格歧义（不擦→`possible=[(2,2)]`；
   擦拭且擦后仍见→`certain=[(2,2)]`）；矛盾定位；**240 个随机小场景上
   求解器逐格判定与“枚举全部候选子集”的暴力最优统计完全一致**。
2. **API + 并发事务测试** `python3 -m pytest tests/`：
   **`19 passed, 1 warning`**（warning 为 Starlette TestClient 的 httpx
   弃用提示，不影响结果）。其中 `tests/test_api.py` 12 个原有端到端用例
   全部保持通过；新增 `tests/test_concurrency.py` 7 个回归用例：
   - 两进程并发、可共存两笔 → 都 200、seq 为 1/2；
   - 两进程并发、互斥两笔 → 一进一退（409 `SCAN_CONTRADICTION`），
     库内仅先生效那笔，退回后复核仍可读；
   - 连续 6 组并发对无 seq 撞车、无 500；
   - 整案提交中途异常 → 几何/扫图/擦拭/快照整体回滚，旧套计数不变；
   - 追加扫图与快照同事务：快照写失败时扫图一并回滚；
   - 读事务单快照：读事务进行中外部提交不改变本事务视图；
   - 子进程在多表写入中途被 `os._exit(2)` 强杀（模拟断电）→
     `PRAGMA integrity_check=ok`，旧一整套（1 案/5 扫图/1 擦拭/1 快照）
     完整保留，新连接复核结论不变。
3. **真实 uvicorn HTTP 端到端（单服务，端口 8000）**：
   - `python3 scripts/demo_flow.py` →
     `E2E RESULT: 28/28 checks passed`，含 /docs、无状态分析、矛盾 409、
     案件 `e2e` 几何→擦拭→5 张扫图增量追加→矛盾 S6 退回带
     `preserved_review`→旧结论/扫图/擦拭保留→整案提交与矛盾整案不覆盖；
   - `python3 scripts/concurrency_flow.py` →
     `CONCURRENCY E2E RESULT: 16/16 checks passed`，含并发追加可共存
     扫图（seq 2/3 不撞车）、并发互斥首扫一进一退、6 轮并发无 500、
     矛盾整案退回后的查询一致性。
4. **两个独立服务进程共用同一 SQLite**（8001 与 8002 两个 uvicorn
   进程，`DARKROOM_DB` 指向同一个库文件），
   `python3 scripts/two_process_flow.py` →
   `TWO-PROCESS RESULT: 9/9 checks passed`。请求显式分发到两个端口，
   验证跨进程写锁：可共存扫图经两进程并发追加后 seq 唯一（2、3）、
   两进程互读一致；互斥首扫一进一退且带 `preserved_review`；5 轮压力
   全部 200。事后核对库内 19 张扫图对应 19 个唯一 `(case_id, seq)`、
   19 条快照，`journal_mode=wal`。
5. **别名/落库抽查**：`/healthz`、裸 `/analyze`、裸 `/review`、
   OpenAPI 共 22 条路径均符合预期；运行期 PRAGMA 实测
   `journal_mode=wal`、`foreign_keys=1`、`busy_timeout=30000`、
   `synchronous=2(FULL)`、连接 `isolation_level=None`（显式事务）。
6. **性能**：求解器本身未改动，20 张扫图、首扫 12 格的随机矛盾场景
   求解约 **2 ms**；演示级场景（含全部逐格判定）约 **50 ms**。写事务
   持锁时间仅为“一次求解 + 本地表写入”，实测并发请求无超时。
7. **静态核对**：`python3 -m py_compile app/*.py scripts/*.py
   tests/*.py` 全部通过；`docker-compose.yml` 经 PyYAML 解析通过，
   解析出构建上下文 `/workspace`、`8000:8000`、命名卷
   `darkroom-data → /data`、`DARKROOM_DB=/data/darkroom.db` 与
   healthcheck，字段与预期一致（Dockerfile/Compose 文件本次未改动）。

复现：

```bash
bash scripts/run_checks.sh                  # self_test(268) + pytest(19) + 编译
uvicorn app.main:app --port 8000 &         # 终端 1
python3 scripts/demo_flow.py                # 28 项 HTTP 断言
python3 scripts/concurrency_flow.py         # 16 项并发/中断 HTTP 断言
# 跨进程：再用同一 DARKROOM_DB 在 8001/8002 起两个 uvicorn
python3 scripts/two_process_flow.py         # 9 项跨进程互斥断言
```

---

## 7. 未完成项与已知限制（如实说明）

1. **未在本沙箱内实际执行 `docker compose build/up`**：该环境内没有
   Docker CLI/守护进程（`which docker` 无结果），也无 root 权限，属
   环境限制。已做的替代验证：`docker-compose.yml` 经 PyYAML 解析通过、
   字段与预期一致；Dockerfile/Compose 本次未改动，沿用原有标准
   `python:3.11-slim` 流程；同一 Python 3.11 版本下以真实 uvicorn（含
   两个进程共用一个 SQLite 的场景）与 TestClient 完整实测，
   268 + 19 + 28 + 16 + 9 项断言全绿。评测环境执行
   `docker compose up --build` 即可；若构建网络无法访问 PyPI，需要在
   Dockerfile 的 `pip install` 处配置内网镜像源。
2. **/docs 的 Swagger UI 静态资源默认走 jsDelivr CDN**：无外网的浏览器里
   Swagger 界面资源可能加载不全，但 `/docs` HTML、`/openapi.json` 与全部
   接口不受影响（自动化测试已验证）。如需完全离线，可后续把
   `swagger-ui-dist` 放入 `app/static` 并本地化 `swagger_js_url`。
3. **旋转中心/轴向需要调用方按其坐标体系明确**：题面只给“方格尺寸 +
   点坐标”，未给网格总尺寸与中心数值；接口默认图像 y-down、中心取
   `center`/网格中心/原点（优先级见第 2 节）。内置演示与全部自测都使用
   显式 `center=[30,30]` + 6×6，结论可独立复算；若评测自带场景的坐标
   约定不同，应在请求中传 `center`/`grid_*`/`y_axis`。
4. 服务面向单机复核演示与小规模案件（首扫 ≤12 格、候选 ≤24、求解毫秒
   级），未做鉴权、多用户与水平扩展。写事务在进程内由 `RLock` 串行、
   跨进程由 SQLite `BEGIN IMMEDIATE` 写锁串行，因此同一时刻全库只有一个
   写事务；对本场景的毫秒级求解足够，若未来需要高写入并发应换用
   client/server 数据库。
5. 擦拭输入按“格号列表”或“坐标点量化到格”处理；若未来擦拭以连续折线
   给出、需要栅格化线段经过的所有格，需在调用方或新增端点中补一步
   画线栅格化（当前题目语义是“擦过的玻璃格”集合，已覆盖）。
6. 按约定未自行创建 git 提交；全部交付物在工作区未提交状态，可直接由
   评测侧打包/运行。

---

## 8. 结论口径备忘

- 输出的格号一律是**底片 0° 首扫坐标系**下的 `[i,j]`（与首扫点量化格
  同编号）；`*_coordinates` 是对应格心在请求坐标单位下的坐标，便于和
  原始点坐标对照。
- “确定有灰”= 所有最少粒数布置都含该底片灰候选；“仍可能有灰”= 至少
  一个最少粒数布置含它但不被所有最优布置强制。非最小布置里才可能出现
  的格不计入 `possible`（严格遵循“取原始灰粒最少的布置”）。
