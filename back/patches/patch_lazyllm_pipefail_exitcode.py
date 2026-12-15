#!/usr/bin/env python3
"""构建期补丁:修复 "python | tee" 管道吞掉真实退出码导致崩溃被误报为 Done。

背景(2026-12-15 Qwen3-14B 部署连环故障排查,受控复现验证):
deploy 层给启动命令追加 `2>&1 | tee log` 归档日志,但 /bin/sh(dash)
不支持 pipefail,管道退出码恒为 tee 的 0。Job.status 依据 sh 的退出码
判定 => **每次 vLLM 崩溃都被 InferServer 读成 Done 而非 Failed**,
触发 Done-branch:pop + stop + 写 cost,记录冻结为 Done + endpoint unknown,
UI 永远显示启动失败(即使后续实例健康)。

修复:用 POSIX 兼容的包装子 shell 落盘 python 的真实退出码,sh 末尾按它退出;
进程被 SIGKILL(外部取消)时无退出码文件,按 Failed 处理(语义一致)。

已验证:dash 下崩溃进程的真实退出码可穿透 tee 正确传播。
"""
import sys

PATTERN = "            if self.temp_folder: cmd += f' 2>&1 | tee {get_log_path(self.temp_folder)}'"

NEW = """            if self.temp_folder:
                # dash 无 pipefail:"python | tee" 的 sh 退出码恒为 tee 的 0,会把崩溃误报成 Done,
                # 触发 InferServer Done-branch 冻结记录。用包装子 shell 落盘真实退出码再按其退出;
                # 进程被 SIGKILL 时无退出码文件,按 Failed 处理(与外部取消语义一致)。
                _log = get_log_path(self.temp_folder)
                cmd = (f'( {{ {cmd}; echo $? > {_log}.exit ; }} ) 2>&1 | tee {_log}'
                       f'; exit $(cat {_log}.exit 2>/dev/null || echo 1)')"""

FILES = [
    'components/deploy/vllm.py',
    'components/deploy/lmdeploy.py',
    'components/deploy/lightllm.py',
    'components/deploy/infinity.py',
    'components/deploy/mindie.py',
]

CANDIDATES = []
for root in (
    "/opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm",
    "/usr/local/lib/python3.10/site-packages/lazyllm",
    "/tmp/LazyLLM/lazyllm",
):
    for rel in FILES:
        CANDIDATES.append(f"{root}/{rel}")

patched = 0
for path in CANDIDATES:
    try:
        src = open(path).read()
    except OSError:
        continue
    if "_log.exit" in src:
        print(f"SKIP(already patched): {path}")
        patched += 1
        continue
    if PATTERN not in src:
        print(f"WARN(anchor not found): {path}")
        continue
    open(path, "w").write(src.replace(PATTERN, NEW))
    print(f"PATCHED: {path}")
    patched += 1

if patched == 0:
    print("ERROR: no file patched, anchors missing")
    sys.exit(1)
