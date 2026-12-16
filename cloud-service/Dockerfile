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

ENV ASCEND_TOOLKIT_HOME=/usr/local/Ascend/ascend-toolkit/latest \
    ASCEND_HOME_PATH=/usr/local/Ascend/ascend-toolkit/latest
ENV LD_LIBRARY_PATH=/usr/local/Ascend/ascend-toolkit/latest/runtime/lib64:/usr/local/Ascend/ascend-toolkit/latest/lib64:/usr/local/Ascend/driver/lib64/common:/usr/local/Ascend/driver/lib64/driver:/usr/local/Ascend/driver:/usr/local/dcmi:/usr/local/bin:$LD_LIBRARY_PATH
