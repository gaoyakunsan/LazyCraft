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
"""已下载模型删除功能的单元测试(设计文档 docs/model-delete-usage-design.md v1.1)。

不连数据库:模型类与查询在模块层面 monkeypatch;文件系统用 pytest tmp_path。
"""

import os
from types import SimpleNamespace

import pytest

from parts.models_hub import delete_service
from parts.models_hub.model import ModelStatus


class FakeQuery:
    """模拟 SQLAlchemy 查询:按 filter 链式收数据集,in_() 支持成员过滤。"""

    def __init__(self, rows):
        self._rows = list(rows)
        self._field = None

    def filter(self, *conds):
        return self

    def filter_by(self, **kw):
        return self

    def in_(self, values):
        self._values = set(values)
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


def _model(**kw):
    base = dict(
        id=37,
        model_name="Qwen2.5-7B-Instruct",
        model_key="Qwen/Qwen2.5-7B-Instruct",
        model_type="local",
        model_from="modelscope",
        model_kind="localLLM",
        builtin_flag=True,
        model_status=ModelStatus.SUCCESS.value,
        model_path="",
        source_info="",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _service_row(sid, mid, tenant_id="t-1", name="svc", gpus=2):
    return SimpleNamespace(
        id=sid, model_id=mid, tenant_id=tenant_id, name=name, model_num_gpus=gpus
    )


# ---------- tenant_key 消歧 ----------

def test_tenant_key_system_space():
    assert delete_service.tenant_key("00000000-0000-0000-0000-000000000001") == "00000000-1"
    assert delete_service.tenant_key("00000000-0000-0000-0000-000000000010") == "00000000-10"


def test_tenant_key_normal_uuid():
    assert delete_service.tenant_key("efb0ed6b-31b4-4008-b14f-6bca03d8aa05") == "efb0ed6b"
    assert delete_service.tenant_key("") == ""
    assert delete_service.tenant_key(None) == ""


# ---------- collect_infer_usage 聚合 ----------

def test_collect_infer_usage_groups_and_dedup_spaces(monkeypatch):
    rows = [
        _service_row(4, 40, tenant_id="efb0ed6b-aaaa", name="Qwen3-14B"),
        _service_row(30001, 40, tenant_id="00000000-0000-0000-0000-000000000001", name="Qwen3-14B"),
        _service_row(30002, 40, tenant_id="efb0ed6b-aaaa", name="Qwen3-14B-2"),
    ]
    monkeypatch.setattr(
        delete_service.InferModelService, "query", FakeQuery(rows)
    )
    monkeypatch.setattr(
        delete_service, "_tenant_name_map",
        lambda ids: {"efb0ed6b-aaaa": "民政", "00000000-0000-0000-0000-000000000001": "个人空间"},
    )
    usage = delete_service.collect_infer_usage([40, 41])
    u40 = usage[40]
    assert u40["service_count"] == 3
    assert len(u40["spaces"]) == 2  # 同空间去重
    assert u40["spaces"][0]["tenant_name"] == "民政"
    assert u40["services"][0]["tenant_key"] == "efb0ed6b"
    assert usage[41]["service_count"] == 0


# ---------- 校验链 ----------

def test_chain_blocks_on_infer_service(monkeypatch):
    model = _model()
    monkeypatch.setattr(
        delete_service.InferModelService, "query", FakeQuery([_service_row(4, 37)])
    )
    monkeypatch.setattr(delete_service, "_tenant_name_map", lambda ids: {"t-1": "民政"})
    monkeypatch.setattr(delete_service, "_workflow_ref_reasons", lambda m: [])
    monkeypatch.setattr(delete_service, "_kb_ref_reasons", lambda m: [])
    monkeypatch.setattr(delete_service, "_child_reasons", lambda m: [])
    reasons, usage = delete_service.collect_delete_reasons(model)
    assert len(reasons) == 1
    assert "推理服务" in reasons[0] and "民政" in reasons[0]
    assert usage["service_count"] == 1


def test_chain_blocks_on_status(monkeypatch):
    monkeypatch.setattr(delete_service.InferModelService, "query", FakeQuery([]))
    monkeypatch.setattr(delete_service, "_workflow_ref_reasons", lambda m: [])
    monkeypatch.setattr(delete_service, "_kb_ref_reasons", lambda m: [])
    monkeypatch.setattr(delete_service, "_child_reasons", lambda m: [])
    for status, keyword in (
        (ModelStatus.DOWNLOAD.value, "下载中"),
        (ModelStatus.DELETING.value, "删除中"),
        (ModelStatus.START.value, "无需删除"),
    ):
        model = _model(model_status=status)
        reasons, _ = delete_service.collect_delete_reasons(model)
        assert len(reasons) == 1 and keyword in reasons[0]


def test_chain_passes_when_no_refs(monkeypatch):
    model = _model(model_path="")
    monkeypatch.setattr(delete_service.InferModelService, "query", FakeQuery([]))
    monkeypatch.setattr(delete_service, "_workflow_ref_reasons", lambda m: [])
    monkeypatch.setattr(delete_service, "_kb_ref_reasons", lambda m: [])
    monkeypatch.setattr(delete_service, "_child_reasons", lambda m: [])
    reasons, usage = delete_service.collect_delete_reasons(model)
    assert reasons == []
    assert usage["service_count"] == 0


# ---------- 路径安全 ----------

def test_path_check_rejects_outside_managed_root(monkeypatch, tmp_path):
    root = tmp_path / "models"
    managed = root / "m1"
    managed.mkdir(parents=True)
    outside = tmp_path / "etc"
    outside.mkdir()
    monkeypatch.setenv("LAZYLLM_MODEL_PATH", str(root))
    ok, real, exists = delete_service._check_model_path(str(outside))
    assert ok is False
    ok, real, exists = delete_service._check_model_path(str(managed))
    assert ok is True and exists is True


def test_path_check_allows_missing_dir(monkeypatch, tmp_path):
    root = tmp_path / "models"
    root.mkdir(parents=True)
    monkeypatch.setenv("LAZYLLM_MODEL_PATH", str(root))
    ok, real, exists = delete_service._check_model_path(str(root / "not-exist"))
    assert ok is True and exists is False
    ok, real, exists = delete_service._check_model_path("")
    assert ok is True and exists is False


def test_path_check_rejects_root_itself(monkeypatch, tmp_path):
    root = tmp_path / "models"
    root.mkdir(parents=True)
    monkeypatch.setenv("LAZYLLM_MODEL_PATH", str(root))
    ok, _, _ = delete_service._check_model_path(str(root))
    assert ok is False


def test_path_check_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv("LAZYLLM_MODEL_PATH", raising=False)
    ok, _, _ = delete_service._check_model_path(str(tmp_path / "any"))
    assert ok is False


# ---------- rename-then-rmtree 后台删除(真实文件系统) ----------

def test_async_delete_renames_and_resets(monkeypatch, tmp_path):
    root = tmp_path / "models"
    model_dir = root / "my-model"
    model_dir.mkdir(parents=True)
    (model_dir / "weight.bin").write_text("x" * 100)

    calls = {"reset": 0, "restore": 0}
    monkeypatch.setattr(
        delete_service, "_reset_downloaded_record",
        lambda mid: calls.__setitem__("reset", calls["reset"] + 1),
    )
    monkeypatch.setattr(
        delete_service.Tenant, "restore_used_storage",
        lambda tid, size: calls.__setitem__("restore", calls["restore"] + 1),
    )

    class _App:
        def app_context(self):
            return _Ctx()

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    delete_service._async_delete(
        _App(), 37, str(model_dir), ModelStatus.SUCCESS.value, 100, "tenant-1"
    )
    assert calls["reset"] == 1
    assert calls["restore"] == 1
    assert not model_dir.exists()                      # 原路径腾出
    leftovers = [p.name for p in root.iterdir()]
    assert all(delete_service.DELETING_DIR_SUFFIX not in n for n in leftovers)  # 残留清干净


def test_async_delete_when_path_missing(monkeypatch, tmp_path):
    calls = {"reset": 0}
    monkeypatch.setattr(
        delete_service, "_reset_downloaded_record",
        lambda mid: calls.__setitem__("reset", calls["reset"] + 1),
    )
    monkeypatch.setattr(delete_service.Tenant, "restore_used_storage", lambda t, s: None)

    class _App:
        def app_context(self):
            return _Ctx()

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    delete_service._async_delete(
        _App(), 37, str(tmp_path / "nope"), ModelStatus.FAILED.value, 0, "t"
    )
    assert calls["reset"] == 1


# ---------- CLI 兜底恢复 ----------

def test_recover_stale_deleting_by_disk_reality(monkeypatch, tmp_path):
    root = tmp_path / "models"
    alive = root / "alive-model"
    alive.mkdir(parents=True)  # 线程死于 rename 前:目录还在 → 回 3
    gone = root / "gone-model"  # 目录不在 → 回 1
    residue = root / ("residue" + delete_service.DELETING_DIR_SUFFIX + "20261219")
    residue.mkdir()
    (residue / "f").write_text("x")

    m_alive = _model(id=1, model_name="alive-model")
    m_gone = _model(id=2, model_name="gone-model")

    class _StaleQuery:
        def __init__(self, rows):
            self._rows = rows

        def filter_by(self, **kw):
            return self

        def all(self):
            return self._rows

    monkeypatch.setattr(
        delete_service.Lazymodel, "query", _StaleQuery([m_alive, m_gone])
    )
    monkeypatch.setenv("LAZYLLM_MODEL_PATH", str(root))

    def _commit():
        pass

    monkeypatch.setattr(delete_service.db.session, "commit", _commit)
    summary = delete_service.recover_stale_deleting(dry_run=False)
    actions = {r["id"]: r["action"] for r in summary["recovered"]}
    assert actions[1] == "restore_success"
    assert actions[2] == "reset_start"
    assert m_alive.model_status == ModelStatus.SUCCESS.value
    assert m_alive.model_path == str(alive)
    assert m_gone.model_status == ModelStatus.START.value
    assert m_gone.model_path == ""
    assert summary["cleaned_dirs"] == [str(residue)]
    assert not residue.exists()
