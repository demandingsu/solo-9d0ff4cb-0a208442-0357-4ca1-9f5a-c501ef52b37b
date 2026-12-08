#!/usr/bin/env bash
# 交付前一键核对：核心求解器自测 + API 测试。
# 用法：bash scripts/run_checks.sh
set -u
cd "$(dirname "$0")/.."

echo "== [1/2] 核心求解器自测（含 240 组暴力枚举交叉核对） =="
python3 scripts/self_test.py || { echo "self_test 失败"; exit 1; }

echo
echo "== [2/2] FastAPI 层 pytest（需要 fastapi/pydantic/httpx/pytest） =="
if python3 -m pytest tests/ -q; then
  echo "pytest 全部通过"
else
  echo "pytest 不可用或失败（Docker 镜像内只保证运行时依赖；可在开发环境安装 requirements-dev.txt）"
  exit 1
fi

echo
echo "全部核对完成。"
