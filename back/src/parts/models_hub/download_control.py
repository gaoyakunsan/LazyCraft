# Copyright (c) 2025 SenseTime. All Rights Reserved.
# Author: LazyLLM Team,  https://github.com/LazyAGI/LazyLLM
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""模型下载的控制设施:取消标记(redis)与下载子进程 runner。

设计(docs/model-delete-usage-design.md §5,二期第 2 项「下载中取消下载」):
- lazyllm 下载器的进度 callback 跑在独立轮询线程且异常被吞,无法据此中断下载;
  因此下载本体放到 spawn 子进程执行,「取消」即终止子进程(SIGTERM),
  进度经 multiprocessing Pipe 回传主进程再推 websocket。
- 取消标记存 redis(带 TTL),请求侧设置、下载循环轮询,跨进程/重启安全;
  下载结束(成功/失败/取消)由调用方清理。
"""

import logging

CANCEL_KEY_TEMPLATE = "model_download_cancel:{model_id}"
CANCEL_TTL_SECONDS = 24 * 3600


def _redis():
    from utils.util_redis import redis_client

    return redis_client


def _cancel_key(model_id):
    return CANCEL_KEY_TEMPLATE.format(model_id=model_id)


def request_cancel(model_id):
    """标记取消请求。返回 False 表示 redis 不可用(调用方可提示稍后再试)。"""
    try:
        _redis().set(_cancel_key(model_id), "1", ex=CANCEL_TTL_SECONDS)
        return True
    except Exception as exc:
        logging.warning("写入下载取消标记失败: %s", exc)
        return False


def is_cancelled(model_id):
    try:
        return bool(_redis().exists(_cancel_key(model_id)))
    except Exception as exc:
        logging.warning("读取下载取消标记失败: %s", exc)
        return False


def clear_cancel(model_id):
    try:
        _redis().delete(_cancel_key(model_id))
    except Exception as exc:
        logging.warning("清理下载取消标记失败: %s", exc)


class DownloadCancelled(Exception):
    """下载被用户取消(内部控制流异常,不直接透出给用户)。"""


def run_download_child(model_key, model_from, access_tokens, conn):
    """spawn 子进程入口:执行下载,进度/结果经 Pipe 回传。

    只依赖 lazyllm,不导入 flask/db(子进程是干净解释器)。
    消息协议: {'type': 'progress', 'n', 'total'} / {'type': 'done', 'result'}
    / {'type': 'error', 'message'}。
    """
    try:
        from lazyllm.components import ModelManager

        manage = ModelManager(model_source=model_from, token=access_tokens or None)
        if access_tokens and not manage.validate_token():
            conn.send({"type": "error", "message": "access token 无效"})
            return

        def _on_progress(n, total):
            try:
                conn.send({"type": "progress", "n": n, "total": total})
            except Exception:  # 管道断裂:主进程已退出/终止,静默
                pass

        result = manage.download(model_key, _on_progress)
        conn.send({"type": "done", "result": result})
    except Exception as exc:
        logging.exception("下载子进程异常: %s", exc)
        try:
            conn.send({"type": "error", "message": str(exc)})
        except Exception:
            pass
