# S4-E2E-045 · 房态、租约与合同台账三方一致性核对脚本

## 0. 本次返修（rework 1/3）

买家意见（平台订单页 `rework_reason` 原文摘录）：

> 交付正文写了仓库 Code-play/dsh-superagent-lab 与 PR #3（分支 agent/clawhunt-2837-f2a3ce6ac282），但这个仓库我们取不到……请按下面任选一种方式重交……把代码放进不用登录就能克隆的 GitHub 仓库（或在这样的仓库上开 PR）；或者交一个 git bundle 文件；或者交一个压缩包，并在交付正文里写明它的 SHA-256。都请附 README 的运行与测试方法。

本次处理（采用第一种方式：公开可克隆仓库）：

- 交付仓库：<https://github.com/Code-play/clawhunt-2837-e2e-reconcile>。仓库为 public，代码在默认分支 `main`，`git clone` 与网页浏览都不需要登录。
- 运行与测试方法：`e2e/README.md` 第 2 节「五分钟跑通」；验收测试命令与 2026-12-01 的 9 条用例实测见 `VERIFICATION.md`。
- 交付代码与上一版一致，未改价格、未扩大范围；本次只修复交付可读性，并补交复跑证据。

## 1. 交付内容

一个可在测试环境 / 预发环境定时运行的只读核对脚本：从会员空间平台读取房态、租约记录、合同台账和驾驶舱出租率，按五项规则比对，输出固定格式的差异 CSV；差异数大于 0 时以非零码退出，供发布流水线或告警系统阻断。

| 交付项 | 位置 |
| --- | --- |
| 只读核对脚本 | `e2e/tools/reconcile_rooms.py` |
| 差异 CSV 样例（一致 / 4 类不一致 / 出租率不一致） | `e2e/samples/` |
| 构造不一致的验收数据集（4 类各 1 条） | `e2e/fixtures/inconsistent_dataset.json` |
| 一致数据集、出租率反例、租户反例 | `e2e/fixtures/consistent_dataset.json`、`occupancy_mismatch_dataset.json`、`tenant_mismatch_dataset.json` |
| 只读 HTTP 桩（记录请求方法，用于证明无写操作） | `e2e/stubs/reconcile_api_stub.py` |
| pytest 验收用例（9 条） | `e2e/tests/test_reconcile_rooms.py` |
| 运行、接口契约、对接点说明 | `e2e/README.md` |
| 条款 → 命令 → 预期 → 实测 | `VERIFICATION.md` |

仓库：<https://github.com/Code-play/clawhunt-2837-e2e-reconcile>（public，默认分支 `main`）。源码、用例与验证记录均在同一仓库。

## 2. 五项比对与差异类型

| # | 规则 | 差异类型 |
| --- | --- | --- |
| 1 | 已租房间必须有覆盖核对日的生效合同，且房态 / 租约 / 合同的租户与到期日一致 | `RENTED_ROOM_CONTRACT_INCONSISTENT` |
| 2 | 生效合同对应的空间必须为已租 | `EFFECTIVE_CONTRACT_ROOM_NOT_RENTED` |
| 3 | 已到期合同对应的房间不得仍为已租 | `EXPIRED_CONTRACT_ROOM_STILL_RENTED` |
| 4 | 开放工位区已租工位数 = 该空间生效合同工位数之和 | `WORKSTATION_COUNT_MISMATCH` |
| 5 | 按工位重算的出租率与驾驶舱指标一致 | `OCCUPANCY_RATE_MISMATCH` |

规则 1 把「无生效合同」与「租户 / 到期日不一致」合并为同一类型，避免同一根因重复报行；规则 3 只处理「存在已到期合同、且无生效合同」的房间，与规则 1 互斥。输出按规则顺序、空间 ID 排序，可重复复跑和 diff。

出租率口径：可租总工位 = 非 `inactive` 空间的容量之和；已租工位 = 已租房间容量 + 已租开放工位区的 `rented_workstations`；比率四舍五入到 4 位小数。驾驶舱若同时返回 `rented_workstations` / `total_workstations`，也一并核对。

## 3. 接口与对接点

脚本只用 GET 读取四个端点，路径可用环境变量覆盖：

| 数据 | 默认端点 | 依赖工单 | 覆盖变量 |
| --- | --- | --- | --- |
| 房态 | `GET /api/v1/space/room-status` | S2-SPACE | `RECONCILE_ROOMS_PATH` |
| 租约 | `GET /api/v1/space/leases` | S2-SPACE | `RECONCILE_LEASES_PATH` |
| 合同 | `GET /api/v1/sales/contracts` | S3-SALES | `RECONCILE_CONTRACTS_PATH` |
| 驾驶舱 | `GET /api/v1/dashboard/occupancy` | S3-DASH | `RECONCILE_DASHBOARD_PATH` |

列表端点返回 JSON 数组或 `{"items": [...]}`，驾驶舱返回单个对象；日期为 ISO `YYYY-MM-DD`。按原单「可先用接口桩或 mock」的约定，本仓库附带同契约的本地桩与虚构数据；真实联调时若字段名不同，只改 `Room / Lease / Contract / Dashboard` 的 `from_payload` 字段映射，五项规则与 CSV 格式不变。字段清单见 `e2e/README.md` 第 3 节。

## 4. 运行方式

```bash
# 只读脚本（示例：预发环境，基准日固定便于复跑）
RECONCILE_ENV=staging \
RECONCILE_BASE_URL=https://staging.example.internal \
uv run --python 3.13 --no-project -- python e2e/tools/reconcile_rooms.py \
  --today 2026-11-30 --output reports/reconcile_rooms_diff.csv

# 本地桩 + 不一致数据集（无需真实平台）
uv run --python 3.13 --no-project -- python e2e/stubs/reconcile_api_stub.py \
  --dataset e2e/fixtures/inconsistent_dataset.json --port 8765
uv run --python 3.13 --no-project -- python e2e/tools/reconcile_rooms.py \
  --base-url http://127.0.0.1:8765 --env test --today 2026-11-30 --output _tmp/diff.csv

# 验收测试
uv run --python 3.13 --with pytest --no-project -- pytest e2e
```

脚本只依赖 Python 3.11+ 标准库，无第三方运行时依赖；pytest 仅用于开发/验收。

## 5. 只读与安全

- `ReadOnlyHttpGetClient` 只提供 `get_json()`，请求显式 `method="GET"`，类上不存在 POST/PUT/PATCH/DELETE。
- 只允许 `RECONCILE_ENV=test/staging/preprod`；`prod` 等生产环境值直接以退出码 2 拒绝，不会发出任何请求。
- 唯一的写操作是本地差异 CSV；不回写房态、租约、合同或驾驶舱。
- 默认绕过环境代理直连内网服务，避免代理变量改变被测地址。
- 验收用例通过桩记录请求：四个端点各 1 次且全部为 GET，详见 `test_script_only_issues_get_requests`。

## 6. 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 无差异，CSV 仅表头 |
| `1` | 检出差异，CSV 有数据行 |
| `2` | 配置 / 网络 / 响应格式错误，结果不可信（不写新 CSV） |

## 7. 验收对应

| 原单验收条款 | 证据 |
| --- | --- |
| 1. 4 类不一致全部检出，CSV 每类 1 行 | `test_four_constructed_inconsistencies_are_detected_once_each`；`e2e/samples/diff_inconsistent.csv` 恰 4 行 |
| 2. 数据一致时退出码 0，CSV 仅表头 | `test_consistent_data_exits_zero_with_header_only_csv`；`e2e/samples/diff_consistent.csv` |
| 3. 只发 GET，无写操作 | `test_script_only_issues_get_requests`；桩请求日志仅 GET |
| 4. 重算出租率与驾驶舱一致 | `test_recalculated_occupancy_matches_dashboard`；反例 `test_occupancy_mismatch_is_reported` |

逐条命令与实测输出见 `VERIFICATION.md`。
