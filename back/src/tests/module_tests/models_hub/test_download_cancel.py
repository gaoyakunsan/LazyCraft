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
"""下载取消功能单测(设计文档二期第 2 项)。

不连 redis:客户端在模块层面 monkeypatch;子进程 runner 用桩 lazyllm 模块。
"""

import sys
import types

from parts.models_hub import download_control as dc


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}

    def set(self, key, value, ex=None):
        self.store[key] = value
        self.ttls[key] = ex

    def exists(self, key):
        return key in self.store

    def delete(self, key):
        self.store.pop(key, None)


def test_cancel_flag_roundtrip(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(dc, "_redis", lambda: fake)
    assert dc.is_cancelled(37) is False
    assert dc.request_cancel(37) is True
    assert dc.is_cancelled(37) is True
    assert fake.ttls[dc._cancel_key(37)] == dc.CANCEL_TTL_SECONDS  # 带 TTL,防残留
    dc.clear_cancel(37)
    assert dc.is_cancelled(37) is False


def test_cancel_key_format():
    assert dc._cancel_key(40) == "model_download_cancel:40"


def test_redis_failure_is_swallowed(monkeypatch):
    def _boom():
        raise RuntimeError("redis down")

    monkeypatch.setattr(dc, "_redis", _boom)
    assert dc.request_cancel(37) is False   # 写失败返回 False,调用方可提示
    assert dc.is_cancelled(37) is False     # 读失败按"未取消"处理
    dc.clear_cancel(37)                     # 清理失败不抛


# ---------- 子进程 runner(桩 lazyllm) ----------

class _ConnRecorder:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


def _install_lazyllm_stub(monkeypatch, validate=True, fail=False, result="/fake/path"):
    class _FakeManager:
        def __init__(self, model_source=None, token=None):
            self.token = token

        def validate_token(self):
            return validate

        def download(self, key, cb):
            if fail:
                raise RuntimeError("hub 爆了")
            cb(1, 2)
            cb(2, 2)
            return result

    stub = types.ModuleType("lazyllm.components")
    stub.ModelManager = _FakeManager
    lazyllm_stub = types.ModuleType("lazyllm")
    monkeypatch.setitem(sys.modules, "lazyllm", lazyllm_stub)
    monkeypatch.setitem(sys.modules, "lazyllm.components", stub)
    return stub


def test_run_download_child_success(monkeypatch):
    _install_lazyllm_stub(monkeypatch)
    conn = _ConnRecorder()
    dc.run_download_child("Qwen3-X", "modelscope", "tok", conn)
    types_sent = [m["type"] for m in conn.sent]
    assert types_sent == ["progress", "progress", "done"]
    assert conn.sent[-1]["result"] == "/fake/path"


def test_run_download_child_bad_token(monkeypatch):
    _install_lazyllm_stub(monkeypatch, validate=False)
    conn = _ConnRecorder()
    dc.run_download_child("Qwen3-X", "modelscope", "bad", conn)
    assert conn.sent == [{"type": "error", "message": "access token 无效"}]


def test_run_download_child_download_error(monkeypatch):
    _install_lazyllm_stub(monkeypatch, fail=True)
    conn = _ConnRecorder()
    dc.run_download_child("Qwen3-X", "modelscope", None, conn)
    assert conn.sent[-1]["type"] == "error"
    assert "hub 爆了" in conn.sent[-1]["message"]


def test_run_download_child_broken_pipe_silenced(monkeypatch):
    _install_lazyllm_stub(monkeypatch)

    class _BrokenConn:
        def send(self, msg):
            raise BrokenPipeError()

    # 管道断裂不应让 runner 抛异常(主进程已终止它)
    dc.run_download_child("Qwen3-X", "modelscope", None, _BrokenConn())
