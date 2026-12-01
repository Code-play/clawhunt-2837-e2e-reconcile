# 房态 / 租约 / 合同台账三方一致性核对（S4-E2E-045）

本目录属于公开仓库 <https://github.com/Code-play/clawhunt-2837-e2e-reconcile>，无需登录即可克隆；代码位于默认分支 `main`。

只读核对脚本，按原单要求读取「房态 + 租约记录 + 合同台账 + 驾驶舱指标」，逐项比对后输出差异清单 CSV。适合在测试环境与预发环境由 cron / systemd timer 定时运行，作为上线前的数据一致性闸门。

- 入口：`e2e/tools/reconcile_rooms.py`
- 运行时：Python 3.11+，只依赖标准库（`urllib` / `csv` / `json`），不需要安装第三方包
- 依赖工单：S2-SPACE（空间与租约）、S3-SALES（业务员工作台 v1）、S3-DASH（管理驾驶舱）。原单允许先用接口桩/mock，本仓库因此附带只读 HTTP 桩与虚构数据；真实联调时只需替换端点路径与字段映射，规则代码不动。

## 1. 目录内容

| 路径 | 用途 |
| --- | --- |
| `e2e/tools/reconcile_rooms.py` | 核对脚本本体（唯一生产入口） |
| `e2e/stubs/reconcile_api_stub.py` | 本地只读 HTTP 桩，记录收到的请求方法/路径 |
| `e2e/fixtures/consistent_dataset.json` | 完全一致的数据集 |
| `e2e/fixtures/inconsistent_dataset.json` | 4 类不一致各 1 条的验收数据集 |
| `e2e/fixtures/occupancy_mismatch_dataset.json` | 仅驾驶舱出租率不一致的反例 |
| `e2e/fixtures/tenant_mismatch_dataset.json` | 仅合同租户与房态/租约不一致的反例 |
| `e2e/tests/test_reconcile_rooms.py` | 验收与边界用例（pytest） |
| `e2e/samples/*.csv` | 由上述数据集实际跑出的差异 CSV 样例 |
| `e2e/tools/generate_samples.py` | 重新生成 `e2e/samples/` 的辅助脚本 |

## 2. 五分钟跑通（本地桩，不触碰任何真实系统）

终端 A 启动桩（默认监听 `127.0.0.1:8765`，并把请求日志写到文件）：

```bash
uv run --python 3.13 --no-project -- python e2e/stubs/reconcile_api_stub.py \
  --dataset e2e/fixtures/inconsistent_dataset.json \
  --host 127.0.0.1 --port 8765 --request-log _tmp/stub-requests.json
```

终端 B 运行核对脚本（`--today` 固定基准日，保证结果可复跑）：

```bash
uv run --python 3.13 --no-project -- python e2e/tools/reconcile_rooms.py \
  --base-url http://127.0.0.1:8765 \
  --env test --today 2026-11-30 \
  --output _tmp/diff.csv
```

- 该数据集应输出 4 行差异，进程退出码为 `1`（Windows PowerShell 用 `$LASTEXITCODE` 查看，bash 用 `echo $?`）。
- 把 `--dataset` 换成 `consistent_dataset.json`，退出码应为 `0`，CSV 只有表头。
- `_tmp/stub-requests.json` 中所有 `method` 都应是 `GET`，这是「只读」的直接证据。

跑测试（同样只连本地随机端口的桩）：

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e
```

## 3. 接口契约与对接点

脚本通过四个 GET 端点取数，全部可以用环境变量改路径：

| 数据源 | 默认路径 | 对应工单 | 环境变量 |
| --- | --- | --- | --- |
| 房态（房间 + 开放工位区） | `GET /api/v1/space/room-status` | S2-SPACE | `RECONCILE_ROOMS_PATH` |
| 租约记录 | `GET /api/v1/space/leases` | S2-SPACE | `RECONCILE_LEASES_PATH` |
| 合同台账 | `GET /api/v1/sales/contracts` | S3-SALES | `RECONCILE_CONTRACTS_PATH` |
| 驾驶舱出租率 | `GET /api/v1/dashboard/occupancy` | S3-DASH | `RECONCILE_DASHBOARD_PATH` |

列表端点返回 JSON 数组，或 `{"items": [...]}`；驾驶舱返回单个 JSON 对象。日期一律 ISO `YYYY-MM-DD`。合同接口需一次返回完整台账（分页需在服务端/网关聚合），脚本不会翻页。若接口需要员工端 Bearer JWT，把令牌放进 `RECONCILE_AUTH_TOKEN` 环境变量（只从环境变量读取，不落盘）。

### 3.1 房态 `room-status`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `room_id` | string | 空间 ID（房间或开放工位区唯一） |
| `space_type` | `room` \| `open_workstation` | 房间 / 开放工位区 |
| `status` | `rented` \| `vacant` \| `inactive` | 当前房态；`inactive` 不计入可租工位总数 |
| `tenant_id` / `tenant_name` | string / null | 当前租户；空置时为 null |
| `lease_end` | date / null | 房态上的到期日 |
| `workstation_capacity` | int > 0 | 该空间工位容量 |
| `rented_workstations` | int / null | 开放工位区已租工位数；房间可省略 |

### 3.2 租约 `leases`

`lease_id`、`space_id`、`tenant_id`、`tenant_name`、`start_date`、`end_date`、`status`。覆盖核对日且 `status ∈ {active, in_force, signed}` 的租约视为有效。

### 3.3 合同 `contracts`

`contract_id`、`space_id`、`tenant_id`、`tenant_name`、`workstation_count`、`start_date`、`end_date`、`status`。覆盖核对日且 `status ∈ {signed, effective, active}` 的合同视为生效；`status = expired` 或 `end_date < 核对日` 视为已到期。接口可以返回全部合同，脚本自己按日期与状态筛选。

### 3.4 驾驶舱 `dashboard`

| 字段 | 说明 |
| --- | --- |
| `occupancy_rate` | 出租率，取值 `[0, 1]`，脚本按 4 位小数比较 |
| `rented_workstations` | 可选；若提供则与重算值比较 |
| `total_workstations` | 可选；若提供则与重算值比较 |

真实联调时若字段名不同，只需改 `reconcile_rooms.py` 里 `Room/Lease/Contract/Dashboard` 的 `from_payload` 映射；五项规则与 CSV 格式不变。软删除记录由接口过滤，脚本不自行猜测 `deleted_at` 语义。

## 4. 五项比对规则与差异类型

| # | 规则 | 差异类型（CSV 第一列） |
| --- | --- | --- |
| 1 | 已租房间必须有覆盖核对日的生效合同，且房态 / 租约 / 合同的租户与到期日一致 | `RENTED_ROOM_CONTRACT_INCONSISTENT` |
| 2 | 生效合同对应的空间必须为已租 | `EFFECTIVE_CONTRACT_ROOM_NOT_RENTED` |
| 3 | 已到期合同对应的房间不得仍为已租 | `EXPIRED_CONTRACT_ROOM_STILL_RENTED` |
| 4 | 开放工位区已租工位数 = 该空间生效合同工位数之和 | `WORKSTATION_COUNT_MISMATCH` |
| 5 | 按工位重算的出租率与驾驶舱指标一致 | `OCCUPANCY_RATE_MISMATCH` |

规则 1 中「无生效合同」与「租户/到期日不一致」合并为同一类型，避免同一个房间因同一根因重复报行；规则 3 只在「存在已到期合同且无生效合同」时报告，与规则 1 互斥。差异按规则顺序、空间 ID 排序，输出稳定可 diff。

重算口径：

- 可租工位总数 = 所有非 `inactive` 空间的 `workstation_capacity` 之和；
- 已租工位数 = 已租房间的容量之和 + 已租开放工位区的 `rented_workstations` 之和；
- 出租率 = 已租工位数 / 可租工位总数，四舍五入到 4 位小数；分母为 0 时视为不可用并报差异。

## 5. 差异 CSV

固定 5 列，UTF-8 编码，逗号分隔，首行永远是表头：

```
类型,房间,合同,期望值,实际值
RENTED_ROOM_CONTRACT_INCONSISTENT,R-101,-,存在覆盖核对日的生效合同（租户与到期日一致）,无生效合同
EFFECTIVE_CONTRACT_ROOM_NOT_RENTED,R-102,C-102,空间状态=rented,房态=vacant
EXPIRED_CONTRACT_ROOM_STILL_RENTED,R-201,C-201,空间状态=vacant（合同已到期）,房态=rented，合同到期日=2026-06-30
WORKSTATION_COUNT_MISMATCH,OW-1,"C-OW1A,C-OW1B",10,12
```

完整样例见 `e2e/samples/diff_inconsistent.csv`；一致数据时只有表头（`e2e/samples/diff_consistent.csv`）。用 Excel 打开时请选择 UTF-8 编码导入。

## 6. 退出码与定时任务

| 退出码 | 含义 | 建议动作 |
| --- | --- | --- |
| `0` | 无差异，CSV 仅表头 | 正常放行 |
| `1` | 检出差异，CSV 有数据行 | 阻断发布并派单核对 |
| `2` | 配置 / 网络 / 响应格式错误，结果不可信 | 告警；此时不会写出新的 CSV，勿把旧文件当成本次结果 |

环境守卫：必须显式提供 `RECONCILE_ENV`（或 `--env`），只接受 `test` / `staging` / `preprod`；`prod` / `production` 等一律拒绝，避免误在生产执行。

cron 示例（预发）：

```cron
30 2 * * * RECONCILE_ENV=staging RECONCILE_BASE_URL=https://staging.example.internal \
  /opt/member-space/venv/bin/python /opt/member-space/e2e/tools/reconcile_rooms.py \
  --output /var/log/member-space/reconcile_rooms_$(date +\%F).csv
```

systemd timer 用同一个命令写进 `ExecStart=`，`OnCalendar=*-*-* 02:30:00`；服务失败即退出码非 0，交给告警系统。脚本本身无状态，重复运行结果只取决于接口数据与 `--today`。

## 7. 只读保证

- `ReadOnlyHttpGetClient` 只暴露 `get_json()`，请求显式 `method="GET"`，类上不存在 POST/PUT/PATCH/DELETE 方法。
- 默认绕过环境代理（内网服务直连），需要时用 `RECONCILE_USE_ENV_PROXY=1` 打开。
- 唯一的写入是本地差异 CSV（`--output`），不会回写房态、租约、合同或驾驶舱。
- 验收用例通过桩记录请求：4 个端点各 1 次，全部为 GET；见 `test_script_only_issues_get_requests`。

## 8. 环境变量一览

| 变量 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `RECONCILE_BASE_URL` | 是 | — | 平台基地址，如 `http://127.0.0.1:8765` |
| `RECONCILE_ENV` | 是 | — | `test` / `staging` / `preprod` |
| `RECONCILE_TODAY` | 否 | 系统日期 | 核对基准日 `YYYY-MM-DD` |
| `RECONCILE_OUTPUT` | 否 | `reports/reconcile_rooms_diff.csv` | 差异 CSV 路径 |
| `RECONCILE_TIMEOUT` | 否 | `10` | 单次 GET 超时（秒） |
| `RECONCILE_AUTH_TOKEN` | 否 | — | 员工端 Bearer JWT；只从环境变量读取 |
| `RECONCILE_ROOMS_PATH` | 否 | `/api/v1/space/room-status` | 房态端点 |
| `RECONCILE_LEASES_PATH` | 否 | `/api/v1/space/leases` | 租约端点 |
| `RECONCILE_CONTRACTS_PATH` | 否 | `/api/v1/sales/contracts` | 合同端点 |
| `RECONCILE_DASHBOARD_PATH` | 否 | `/api/v1/dashboard/occupancy` | 驾驶舱端点 |
| `RECONCILE_USE_ENV_PROXY` | 否 | 关闭 | 设为 `1` 时使用环境代理 |

## 9. 验证记录

条款 → 命令 → 预期 → 实测见仓库根目录 `VERIFICATION.md`；交付说明见 `SOLUTION.md`。
