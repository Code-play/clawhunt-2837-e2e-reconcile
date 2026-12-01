# ClawHunt #2837 · S4-E2E-045 房态、租约与合同台账三方一致性核对脚本

本仓库是 ClawHunt #2837（S4-E2E-045）的交付物。仓库公开，无需登录即可克隆：

```bash
git clone https://github.com/Code-play/clawhunt-2837-e2e-reconcile.git
```

| 内容 | 位置 |
| --- | --- |
| 只读核对脚本 | `e2e/tools/reconcile_rooms.py` |
| 运行方法、接口契约与对接点 | `e2e/README.md` |
| 交付说明（含本次返修处理） | `SOLUTION.md` |
| 条款 → 命令 → 预期 → 实测 | `VERIFICATION.md` |

## 快速运行（本地桩，不触碰真实系统）

```bash
# 1) 启动只读 HTTP 桩（不一致数据集，4 类各 1 条）
uv run --python 3.13 --no-project -- python e2e/stubs/reconcile_api_stub.py \
  --dataset e2e/fixtures/inconsistent_dataset.json --host 127.0.0.1 --port 8765

# 2) 运行核对脚本：应输出 4 行差异并以退出码 1 结束
uv run --python 3.13 --no-project -- python e2e/tools/reconcile_rooms.py \
  --base-url http://127.0.0.1:8765 --env test --today 2026-11-30 --output _tmp/diff.csv

# 3) 验收测试（9 条）
uv run --python 3.13 --with pytest --no-project -- pytest e2e
```

脚本只依赖 Python 3.11+ 标准库，无第三方运行时依赖；pytest 仅用于开发与验收。
