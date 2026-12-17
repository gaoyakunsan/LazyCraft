# cloud-service(AMS 推理 31340 / FT 微调 31341)服务镜像
#
# 环境层:本地固化的基础镜像(由原 registry.cn-hangzhou.aliyuncs.com/lazyllm/lazyllm:0b1a31c
#   docker tag 而来,conda 环境 torch/vllm 等依赖与其完全一致,不再依赖远端仓库拉取)
# 源码层:本仓库 cloud-service/lazyllm,即 LazyLLM 0b1a31c(v0.7.1)源码,
#   修改源码后执行: docker build -t lazycraft/cloud-service:0b1a31c-src ./
#   再 docker compose up -d cloud-service 生效
FROM lazycraft/cloud-service-base:0b1a31c

# 先清空再放入,保证与仓库源码严格一致(避免残留上游已删除的旧文件)
COPY lazyllm /tmp/lazyllm_src
RUN rm -rf /opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm \
    && mv /tmp/lazyllm_src /opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm \
    && find /opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm -name '__pycache__' -type d -exec rm -rf {} +

# ===== 昇腾 NPU 适配(Ascend 910B4 x6,宿主机驱动 25.5.1)=====
# CANN 8.2.RC1 toolkit + 910b kernels,与容器内 torch 2.7.1 / vllm 0.10.1 配套:
# torch-npu==2.7.1.post11 + vllm-ascend==0.11.0(均 --no-deps 跳过对 torch 本地版本号 +cpu 的约束)
COPY cann/toolkit.run /tmp/cann/toolkit.run
COPY cann/kernels.run /tmp/cann/kernels.run
RUN bash /tmp/cann/toolkit.run --install --quiet \
    && bash /tmp/cann/kernels.run --install --quiet \
    && rm -rf /tmp/cann \
    && /opt/miniconda3/envs/lazyllm/bin/pip install --no-cache-dir --no-deps \
        torch-npu==2.7.1.post11 vllm-ascend==0.11.0 \
        -i https://pypi.tuna.tsinghua.edu.cn/simple

# vllm 0.11.0 精确依赖 compressed-tensors==0.11.0,基础镜像里是 0.10.2(缺 is_match 等符号):
# 部署 AWQ 等量化模型时 vllm 导入 compressed_tensors 报
# "ImportError: cannot import name 'is_match' from 'compressed_tensors.utils'",启动即崩
RUN /opt/miniconda3/envs/lazyllm/bin/pip install --no-cache-dir \
    compressed-tensors==0.11.0 -i https://pypi.tuna.tsinghua.edu.cn/simple

# vllm 必须与 vllm-ascend 0.11.0 配对升级到 0.11.0(基础镜像里是 0.10.1,缺
# vllm/config/speculative 等模块,vllm_ascend patch 导入即崩)。--no-deps 不动
# torch 2.7.1;2026-12-15 起旧容器内即为此组合并经长 prompt E2E 验证,勿改回
RUN /opt/miniconda3/envs/lazyllm/bin/pip install --no-cache-dir --no-deps \
    vllm==0.11.0 -i https://pypi.tuna.tsinghua.edu.cn/simple

# 修补 vllm-ascend sampler:top_k 关闭(k=None)时把 None 传进 aclnnApplyTopKTopP,
# 第一个带 top_p 的请求即 EZ1001 引擎崩溃(生产事故 2026-12-17)。补丁脚本幂等,
# 且在 vllm-ascend 升级导致目标块不存在时会报错阻断构建,防止补丁悄悄失效
COPY patches/patch_vllm_ascend_sampler.py /tmp/patch_vllm_ascend_sampler.py
RUN /opt/miniconda3/envs/lazyllm/bin/python /tmp/patch_vllm_ascend_sampler.py \
    && rm /tmp/patch_vllm_ascend_sampler.py

# nnal/atb 是 torch_npu 的硬依赖:torch_npu 2.7.1.post11 的 op_plugin/atb 在
# worker 初始化时 torch.ops.load_library(libatb.so),缺 libatb.so 引擎起不来
# ("OSError: libatb.so: cannot open shared object file")。包来源:
# ascend-repo.obs.cn-east-2.myhuaweicloud.com(CANN 8.2.RC1 配套),
# 装到 /usr/local/Ascend/nnal,compose entrypoint 会 source nnal/atb/set_env.sh
COPY cann/nnal.run /tmp/cann/nnal.run
# 注意:atb 安装器强依赖 ASCEND_TOOLKIT_HOME,而本文件末尾的 ENV 在此步之后才
# 生效,必须在此显式导出,否则报 "Check owner failed, please check env
# ASCEND_TOOLKIT_HOME or ASCEND_NNAE_HOME is set"
RUN export ASCEND_TOOLKIT_HOME=/usr/local/Ascend/ascend-toolkit/latest \
        ASCEND_HOME_PATH=/usr/local/Ascend/ascend-toolkit/latest \
    && bash /tmp/cann/nnal.run --install --quiet \
    || { echo '=== ascend_nnal_install.log ==='; tail -40 /var/log/ascend_seclog/ascend_nnal_install.log; \
         echo '=== cann_atb_install.log ==='; tail -60 /var/log/cann_atb_log/cann_atb_install.log 2>/dev/null; exit 1; } \
    && rm -rf /tmp/cann

ENV ASCEND_TOOLKIT_HOME=/usr/local/Ascend/ascend-toolkit/latest \
    ASCEND_HOME_PATH=/usr/local/Ascend/ascend-toolkit/latest
ENV LD_LIBRARY_PATH=/usr/local/Ascend/ascend-toolkit/latest/runtime/lib64:/usr/local/Ascend/ascend-toolkit/latest/lib64:/usr/local/Ascend/driver/lib64/common:/usr/local/Ascend/driver/lib64/driver:/usr/local/Ascend/driver:/usr/local/dcmi:/usr/local/bin:$LD_LIBRARY_PATH
