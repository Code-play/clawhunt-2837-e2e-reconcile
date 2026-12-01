# S4-E2E-045 验证记录

本文件按「条款 → 命令 → 预期 → 实测」记录原单验收条款与工单完成标准。所有结论均可用下列命令复跑；数据均为虚构，未连接任何真实系统。

## 0. 验证环境

| 项 | 值 |
| --- | --- |
| 运行时间 | 2026-12-01（Asia/Shanghai；返修重交后的复跑） |
| 操作系统 | Windows 11 |
| Python | 3.13.14（通过 uv 运行；脚本要求 3.11+） |
| pytest | 9.2.0 |
| 运行方式 | `uv run --python 3.13 [--with pytest] --no-project -- ...` |
| 真实依赖 | 无；使用仓库内只读 HTTP 桩与虚构数据（原单允许 mock 先行） |

通用复跑命令（在仓库根目录执行）：

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e
```

## 0.1 返修处理（rework 1/3）

买家打回原因：上一版把代码放在私有仓库 `Code-play/dsh-superagent-lab` 的 PR #3（分支 `agent/clawhunt-2837-f2a3ce6ac282`）上，买家与平台留存都无法读取；要求改为无需登录即可读取的交付（公开仓库 / git bundle / 带 SHA-256 的压缩包，三选一），并附 README 的运行与测试方法。

本次按买家给出的第一种方式重交：

- 公开仓库：<https://github.com/Code-play/clawhunt-2837-e2e-reconcile>，代码在默认分支 `main`，`git clone` 与网页浏览都不需要登录。
- 仓库可见性核对：`gh api repos/Code-play/clawhunt-2837-e2e-reconcile --jq '.visibility'` 返回 `public`（2026-12-01 实测）。
- 匿名读取核对：不带任何凭据请求 `https://api.github.com/repos/Code-play/clawhunt-2837-e2e-reconcile`，HTTP 200，响应含 `"private":false`、`"visibility":"public"`（2026-12-01 实测）；说明买家无需登录即可读取仓库。
- 交付代码与上一版一致，未改价格、未扩大范围；本次只修复可读性，并按同一套命令复跑验收证据。

## 1. 原单验收条款

### 条款 1：4 类人为不一致全部检出，CSV 每类 1 行

命令：

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e -o addopts="" -v \
  -k four_constructed_inconsistencies
```

预期：用例通过；`e2e/fixtures/inconsistent_dataset.json` 产生恰好 4 行数据，四种类型各 1 行。

实测（PASSED）：

```
e2e\tests\test_reconcile_rooms.py::test_four_constructed_inconsistencies_are_detected_once_each PASSED
```

实际 CSV（`e2e/samples/diff_inconsistent.csv`，由 `e2e/tools/generate_samples.py` 生成）：

```csv
类型,房间,合同,期望值,实际值
RENTED_ROOM_CONTRACT_INCONSISTENT,R-101,-,存在覆盖核对日的生效合同（租户与到期日一致）,无生效合同
EFFECTIVE_CONTRACT_ROOM_NOT_RENTED,R-102,C-102,空间状态=rented,房态=vacant
EXPIRED_CONTRACT_ROOM_STILL_RENTED,R-201,C-201,空间状态=vacant（合同已到期）,房态=rented，合同到期日=2026-06-30
WORKSTATION_COUNT_MISMATCH,OW-1,"C-OW1A,C-OW1B",10,12
```

四条分别对应：已租房间无生效合同、生效合同空间未出租、到期合同房间仍为已租、开放工位区工位数与生效合同之和不一致。测试同时断言 `Counter(类型)` 四种类型各 1、房间集合为 `{R-101, R-102, R-201, OW-1}`、每行 5 列且期望/实际非空。

### 条款 2：数据一致时退出码 0，CSV 仅表头

命令：

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e -o addopts="" -v \
  -k consistent_data_exits_zero
```

预期：退出码 `0`；CSV 恰有 1 行（表头）。

实测（PASSED）：

```
e2e\tests\test_reconcile_rooms.py::test_consistent_data_exits_zero_with_header_only_csv PASSED
```

同一条款的实际 CLI 复跑（本地桩 `e2e/fixtures/consistent_dataset.json`，端口 8782）：

```
[reconcile_rooms] env=test base=http://127.0.0.1:8782 today=2026-11-30
[reconcile_rooms] fetched rooms=5 leases=3 contracts=4
[reconcile_rooms] OK: no differences -> _tmp\diff-consistent.csv
cli exit: 0
```

CSV 全文：

```csv
类型,房间,合同,期望值,实际值
```

差异数大于 0 时非零退出（同一脚本，`inconsistent_dataset.json`，端口 8781）：

```
[reconcile_rooms] env=test base=http://127.0.0.1:8781 today=2026-11-30
[reconcile_rooms] fetched rooms=5 leases=3 contracts=4
[reconcile_rooms] DIFFERENCES: 4 (EFFECTIVE_CONTRACT_ROOM_NOT_RENTED=1, EXPIRED_CONTRACT_ROOM_STILL_RENTED=1, RENTED_ROOM_CONTRACT_INCONSISTENT=1, WORKSTATION_COUNT_MISMATCH=1) -> _tmp\diff-inconsistent.csv
cli exit: 1
```

### 条款 3：只发 GET，无写操作

命令：

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e -o addopts="" -v \
  -k script_only_issues_get_requests
```

预期：桩记录到的四个业务请求全部为 `GET`，不存在 POST / PUT / PATCH / DELETE；每个端点恰好 1 次。

实测（PASSED；断言 `methods == {"GET"}`、与写方法集合无交集、四个路径各 1 次）：

```
e2e\tests\test_reconcile_rooms.py::test_script_only_issues_get_requests PASSED
```

独立 CLI 复跑的桩请求日志（`_tmp/stub-requests-inconsistent.json`）：

```
GET /api/v1/space/room-status
GET /api/v1/space/leases
GET /api/v1/sales/contracts
GET /api/v1/dashboard/occupancy
```

脚本实现层面：`ReadOnlyHttpGetClient` 只有 `get_json()` 一个请求方法，`urllib.request.Request(..., method="GET")`；不存在任何写接口调用。唯一的文件写入是本地差异 CSV。

### 条款 4：重算出租率与驾驶舱一致

命令：

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e -o addopts="" -v \
  -k "recalculated_occupancy or occupancy_mismatch"
```

预期：一致数据集不出现 `OCCUPANCY_RATE_MISMATCH`；驾驶舱值被改坏时恰报 1 行，且同时给出重算值与驾驶舱值。

实测（2 PASSED）：

```
e2e\tests\test_reconcile_rooms.py::test_recalculated_occupancy_matches_dashboard PASSED
e2e\tests\test_reconcile_rooms.py::test_occupancy_mismatch_is_reported PASSED
```

一致数据集重算结果：已租工位 4 + 6 + 12 = 22，可租总工位 4 + 4 + 6 + 20 + 10 = 44，出租率 `22/44 = 0.5000`，与驾驶舱 `0.5` 一致。

反例 CSV（`e2e/samples/diff_occupancy_mismatch.csv`）：

```csv
类型,房间,合同,期望值,实际值
OCCUPANCY_RATE_MISMATCH,-,-,重算出租率=0.5000（22/44）,出租率不一致：重算=0.5000，驾驶舱=0.4700；已租工位数不一致：重算=22，驾驶舱=21
```

## 2. 工单完成标准

| 标准 | 证据 | 结果 |
| --- | --- | --- |
| c1 产出 `e2e/tools/reconcile_rooms.py` 与差异 CSV | 脚本、`e2e/samples/*.csv` | 通过 |
| c2 覆盖五项比对规则 | 第 4 节规则表；`test_*` 分别覆盖 | 通过 |
| c3 4 类不一致各 1 条并全部检出 | 条款 1 的用例与 CSV | 通过 |
| c4 一致退出 0 / 有差异非零退出 | 条款 2 的 CLI 实测（0 / 1） | 通过 |
| c5 只发 GET（mock 记录请求方法） | 条款 3 的用例与请求日志 | 通过 |
| c6 可复现命令与实际输出 | 本文件全部命令与输出 | 通过 |
| c7 交付可被买家读取 | 公开仓库 `https://github.com/Code-play/clawhunt-2837-e2e-reconcile`（默认分支 main） | 通过 |

## 3. 全量测试输出

```bash
uv run --python 3.13 --with pytest --no-project -- pytest e2e -o addopts="" -v
```

实测（2026-12-01）：

```
platform win32 -- Python 3.13.14, pytest-9.2.0, pluggy-1.7.0
rootdir: ...\e2e
configfile: pytest.ini
collected 9 items

e2e\tests\test_reconcile_rooms.py::test_consistent_data_exits_zero_with_header_only_csv PASSED
e2e\tests\test_reconcile_rooms.py::test_four_constructed_inconsistencies_are_detected_once_each PASSED
e2e\tests\test_reconcile_rooms.py::test_script_only_issues_get_requests PASSED
e2e\tests\test_reconcile_rooms.py::test_recalculated_occupancy_matches_dashboard PASSED
e2e\tests\test_reconcile_rooms.py::test_occupancy_mismatch_is_reported PASSED
e2e\tests\test_reconcile_rooms.py::test_tenant_mismatch_between_room_and_contract_is_reported PASSED
e2e\tests\test_reconcile_rooms.py::test_draft_contract_is_reported_as_missing_not_expired PASSED
e2e\tests\test_reconcile_rooms.py::test_production_environment_is_refused PASSED
e2e\tests\test_reconcile_rooms.py::test_missing_base_url_exits_with_config_error PASSED

9 passed in 4.07s
```

边界用例说明：

- `test_tenant_mismatch_between_room_and_contract_is_reported`：覆盖规则 1 中「租户 / 到期日一致」的另一半，防止只测「无合同」。
- `test_draft_contract_is_reported_as_missing_not_expired`：草稿合同不属于「已到期」，应归入规则 1 的「无生效合同」，不能误报规则 3。
- `test_production_environment_is_refused`：`RECONCILE_ENV=prod` 时退出码 2 且不发起请求。
- `test_missing_base_url_exits_with_config_error`：缺少基地址时退出码 2，不写 CSV。

## 4. 五项规则明细

| # | 规则 | 实现位置（`e2e/tools/reconcile_rooms.py`） | 类型 |
| --- | --- | --- | --- |
| 1 | 已租房间必须有生效合同，租户 / 到期日三方一致 | `_check_rented_room` | `RENTED_ROOM_CONTRACT_INCONSISTENT` |
| 2 | 生效合同空间必须为已租 | `_check_effective_contract_space` | `EFFECTIVE_CONTRACT_ROOM_NOT_RENTED` |
| 3 | 到期合同房间不得仍为已租 | `_check_expired_contract_room` | `EXPIRED_CONTRACT_ROOM_STILL_RENTED` |
| 4 | 开放工位区已租工位数 = 生效合同工位数之和 | `_check_workstation_area` | `WORKSTATION_COUNT_MISMATCH` |
| 5 | 重算出租率与驾驶舱一致 | `_recalculated_occupancy` / `_check_occupancy` | `OCCUPANCY_RATE_MISMATCH` |

规则 1 与规则 3 的优先级：房间无生效合同时，若存在已到期合同则由规则 3 报 `EXPIRED_CONTRACT_ROOM_STILL_RENTED`；否则由规则 1 报 `RENTED_ROOM_CONTRACT_INCONSISTENT`，保证同一房间不会因同一根因出现两行。

## 5. 复跑注意事项

- 基准日通过 `--today` / `RECONCILE_TODAY` 固定；不传时使用系统日期。测试固定为 `2026-11-30`，因此合同「生效 / 到期」边界可复现。
- 桩端口每次可用随机端口（pytest 内）或固定端口（手工演示）；脚本默认绕过环境代理，若目标需要代理可设 `RECONCILE_USE_ENV_PROXY=1`。
- 退出码 `2` 表示结果不可信，此时脚本不会更新 CSV；定时任务应把 `2` 与 `1` 分开告警。
- 样例 CSV 可用 `uv run --python 3.13 --no-project -- python e2e/tools/generate_samples.py` 重新生成，输出与仓库内文件一致。
