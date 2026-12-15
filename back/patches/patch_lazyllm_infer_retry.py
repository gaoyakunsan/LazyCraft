#!/usr/bin/env python3
"""构建期补丁:降低 InferServer 部署重试次数,避免重试风暴占用 NPU。

背景:lazyllm/tools/infer_service/serve.py 中 launcher retry=30,
每次重试前 verify 最多等 600s,即一次部署最多翻滚 5~6 小时、
拉起 30 个 vLLM 实例。当首次实例成功占卡后,后续重试全部
NPU OOM(Engine core initialization failed),并留下大量
濒死 EngineCore 孤儿进程。

修复:retry 降为 3。配合 patch_lazyllm_npu_launcher.py 的
空闲卡选择逻辑,重试也能落在空闲卡上,不再固定撞卡。
"""
import sys

CANDIDATES = [
    "/opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm/tools/infer_service/serve.py",
    "/usr/local/lib/python3.10/site-packages/lazyllm/tools/infer_service/serve.py",
]

OLD = "retry=30"
NEW = "retry=3"

for path in CANDIDATES:
    try:
        src = open(path).read()
    except OSError:
        continue
    if "retry=3)" in src or "retry=3," in src:
        print(f"SKIP(already patched): {path}")
        continue
    if OLD not in src:
        print(f"WARN(anchor not found): {path}")
        sys.exit(1)
    open(path, "w").write(src.replace(OLD, NEW))
    print(f"PATCHED: {path}")
