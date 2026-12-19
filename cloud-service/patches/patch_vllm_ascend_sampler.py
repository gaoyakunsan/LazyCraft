#!/usr/bin/env python
"""修补 vllm-ascend 0.11.0 sampler,修复 top_k 关闭时首个请求打崩 NPU 引擎的问题。

根因: vLLM 会把 top_k=0/-1/超词表 归一化为 k=None(语义: 关闭 top-k)。
vllm_ascend/sample/sampler.py 的 _apply_top_k_top_p 在 k=None 但 p 生效时,
仍把 None 直接传给 torch_npu.npu_top_k_top_p,底层 aclnnApplyTopKTopP 收到
null 参数抛 EZ1001,multiproc_executor 判死整个引擎,vLLM 进程全部退出。
(生产事故 2026-12-17: 个人空间启动 Qwen3-14B 后第一个请求即崩,AMS 状态
停留在 Done 形成假活。)

修复: k 缺失/非法(<=0 或 >=词表)时补成"不过滤"的张量(k=词表大小),
p 缺失时补成 1.0(不过滤),再走原有分支。

幂等: 补丁带特征串,重复执行直接跳过。目标块找不到时报非零退出,
阻断镜像构建,防止 vllm-ascend 升级后补丁悄悄失效。
"""
import importlib.util
import sys

OLD = '''        if p is None and k is None:
            return logits
        # npu_top_k_top_p uses the operator aclnnApplyTopKTopP, but aclnnApplyTopKTopP currently does not support 310P
        if not is_310p():
            # npu_top_k_top_p requires parameter k ranged from 1 to 1024
            if k is None or 1 <= int(k.max()) <= 1024:
                # npu_top_k_top_p's parameter order is (logits, p, k), not (logits, k, p)
                return torch_npu.npu_top_k_top_p(logits, p, k)
'''

NEW = '''        if p is None and k is None:
            return logits
        # LazyCraft patch (see patches/patch_vllm_ascend_sampler.py):
        # aclnnApplyTopKTopP 不接受 None 参数,而 vLLM 会把 top_k=0/-1/超词表
        # 归一化为 k=None。k 缺失或非法时补成"不过滤"(k=词表大小),
        # p 缺失时补成 1.0,避免 None 传进 NPU 算子导致引擎崩溃。
        vocab = logits.shape[1]
        # npu_top_k_top_p (aclnnApplyTopKTopP) 只接受 int32 的 k,vLLM 原代码传入的就是 int32,
        # 这里必须保持 int32,用 int64 会报 EZ1001 直接打崩引擎。
        if k is None:
            k = torch.full((logits.shape[0],), vocab, dtype=torch.int32, device=logits.device)
        else:
            k = k.masked_fill((k < 1) | (k >= vocab), vocab).to(torch.int32)
        if p is None:
            p = torch.full((logits.shape[0],), 1.0, dtype=logits.dtype, device=logits.device)
        # npu_top_k_top_p uses the operator aclnnApplyTopKTopP, but aclnnApplyTopKTopP currently does not support 310P
        if not is_310p():
            # npu_top_k_top_p requires parameter k ranged from 1 to 1024
            if 1 <= int(k.max()) <= 1024:
                # npu_top_k_top_p's parameter order is (logits, p, k), not (logits, k, p)
                return torch_npu.npu_top_k_top_p(logits, p, k)
'''

MARK = 'LazyCraft patch'


def main():
    spec = importlib.util.find_spec('vllm_ascend.sample.sampler')
    if spec is None or not spec.origin:
        print('patch: 未找到 vllm_ascend.sample.sampler,跳过(非 NPU 环境?)')
        return
    path = spec.origin
    with open(path, 'r', encoding='utf-8') as f:
        src = f.read()

    if MARK in src:
        print(f'patch: 已应用,跳过: {path}')
        return
    if OLD not in src:
        print(f'patch: 目标代码块不存在(vllm-ascend 版本可能已变化),拒绝修改: {path}', file=sys.stderr)
        sys.exit(1)

    patched = src.replace(OLD, NEW, 1)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(patched)
    import py_compile
    py_compile.compile(path, doraise=True)
    print(f'patch: 应用成功: {path}')


if __name__ == '__main__':
    main()
