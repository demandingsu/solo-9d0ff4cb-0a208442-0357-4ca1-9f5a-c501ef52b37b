#!/usr/bin/env bash
# 交付前一键核对：核心求解器自测 + API/并发事务测试。
# 用法：bash scripts/run_checks.sh
set -u
cd "$(dirname "$0")/.."

echo "== [1/3] 核心求解器自测（含 240 组暴力枚举交叉核对） =="
python3 scripts/self_test.py || { echo "self_test 失败"; exit 1; }

echo
echo "== [2/3] FastAPI 层 pytest（接口端到端 + 多进程并发/原子事务回归） =="
if python3 -m pytest tests/ -q; then
  echo "pytest 全部通过"
else
  echo "pytest 不可用或失败（Docker 镜像内只保证运行时依赖；可在开发环境安装 requirements-dev.txt）"
  exit 1
fi

echo
echo "== [3/3] 静态编译核对 =="
python3 -m py_compile app/*.py scripts/*.py tests/*.py && echo "py_compile 通过"

echo
echo "全部核对完成。"
echo "运行中的服务还可另跑："
echo "  python3 scripts/demo_flow.py            # 28 项 HTTP 端到端断言"
echo "  python3 scripts/concurrency_flow.py     # 单服务并发上报/矛盾退回/查询一致性"
echo "  python3 scripts/two_process_flow.py     # 两个服务进程共用同一 SQLite 的跨进程互斥"
