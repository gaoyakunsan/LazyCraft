#!/usr/bin/env python3
"""构建期补丁:兼容 modelscope 1.40.x 的 get_model_files 返回结构。

modelscope 1.40.3 的 get_model_files(recursive=True) 返回的字典只含
'Path' / 'Size' 两个键,不再包含 'Type' / 'Sha256':
    KeyError: 'Type'
导致模型管理页面从 ModelScope 下载模型(如 Qwen3-32B)直接失败。

修复:键缺失时按 blob 处理、SHA 用 .get 兜底(SHA 仅用于断点续传比对,
缺失不影响下载本身,真正下载走 modelscope.snapshot_download)。
"""
import sys

CANDIDATES = [
    # 镜像内已安装的 lazyllm
    "/usr/local/lib/python3.10/site-packages/lazyllm/components/utils/downloader/model_downloader.py",
    # 安装前的源码目录(COPY LazyLLM /tmp/LazyLLM)
    "/tmp/LazyLLM/lazyllm/components/utils/downloader/model_downloader.py",
]

OLD = """        for item in orgin_info:
            if item['Type'] == 'blob':
                hub_model_info.append({
                    'Path': item['Path'],
                    'Size': item['Size'],
                    'SHA': item['Sha256']
                })"""

NEW = """        for item in orgin_info:
            # modelscope 1.40.x 返回结构无 'Type'/'Sha256' 键,缺失时按 blob 处理
            if item.get('Type', 'blob') == 'blob':
                hub_model_info.append({
                    'Path': item['Path'],
                    'Size': item.get('Size', 0),
                    'SHA': item.get('Sha256', '')
                })"""

for path in CANDIDATES:
    try:
        src = open(path).read()
    except OSError:
        continue
    if "item.get('Type', 'blob')" in src:
        print(f"SKIP(already patched): {path}")
        continue
    if OLD not in src:
        print(f"WARN(anchor not found): {path}")
        continue
    open(path, "w").write(src.replace(OLD, NEW))
    print(f"PATCHED: {path}")
