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
"""已下载模型的删除服务(设计文档 docs/model-delete-usage-design.md v1.1)。

职责:
- 卡片使用情况聚合 `collect_infer_usage`(被 /mh/list 与删除预览共用);
- 删除校验链 `collect_delete_reasons`(推理服务/工作流/子模型/知识库/路径安全);
- 删除预览 `preview_delete` 与执行 `execute_delete`(rename-then-rmtree);
- CLI 兜底 `recover_stale_deleting`(status=5 残留回退 + .deleting_* 残留清理)。

设计要点(为什么这么做):
- 内置清单的删除语义是"移除本地副本":行保留、model_status 回 START(1)、
  model_path 清空,支持再次下载;重新下载后推理按模型名重新解析目录即可恢复。
- rename-then-rmtree:先原子改名腾出原路径再后台删,防止重新下载撞上
  下载完成逻辑中"目录已存在,直接使用"分支而复用半删残缺目录。
- 全程零表结构迁移:状态复用 model_status(枚举加 DELETING=5),审计走 LogService。
"""

import logging
import os
import shutil
from datetime import datetime
from threading import Thread

from flask import current_app

from libs.filetools import FileTools
from models.model_account import Tenant
from parts.app.model import WorkflowRefer
from parts.inferservice.model import InferModelService
from parts.knowledge_base.model import FileRecord, KnowledgeBase
from parts.logs import Action, LogService, Module
from utils.util_database import db

from .model import Lazymodel, ModelStatus

DELETING_DIR_SUFFIX = ".deleting_"


def tenant_key(tenant_id):
    """生成空间的消歧短标识。

    系统内置空间 id 形如 00000000-0000-0000-0000-000000000001,展示为
    "00000000-01";普通 uuid 取前 8 位。仅用于与同名空间区分展示。
    """
    if not tenant_id:
        return ""
    tid = str(tenant_id)
    if tid.startswith("00000000-"):
        last = tid.split("-")[-1].lstrip("0") or "0"
        return "00000000-{}".format(last)
    return tid[:8]


def _empty_usage(model_id):
    return {
        "service_count": 0,
        "spaces": [],
        "services": [],
        "workflow_refs": [],
        "knowledge_base_refs": [],
        "child_models": [],
    }


def _tenant_name_map(tenant_ids):
    """批量查空间名,返回 {tenant_id: name};查不到的回退用 tenant_key。"""
    ids = {t for t in tenant_ids if t}
    if not ids:
        return {}
    try:
        rows = Tenant.query.filter(Tenant.id.in_(ids)).all()
        return {t.id: t.name for t in rows}
    except Exception as exc:  # pragma: no cover - DB 异常不应拖垮聚合
        logging.warning("查询空间名称失败: %s", exc)
        return {}


def collect_infer_usage(model_ids):
    """批量聚合推理服务使用情况。

    供 /mh/list 卡片与删除预览共用,一次查询覆盖页内全部模型,避免 N+1。

    Args:
        model_ids (list[int]): 模型 id 集合。

    Returns:
        dict: {model_id: {"service_count": int, "spaces": [...], "services": [...]}}。
        查询失败时返回空 usage,不影响列表主流程。
    """
    ids = list({int(mid) for mid in model_ids if mid})
    usage = {mid: _empty_usage(mid) for mid in ids}
    if not ids:
        return usage
    try:
        rows = (
            InferModelService.query.filter(
                InferModelService.model_id.in_(ids)
            ).all()
        )
    except Exception as exc:
        logging.warning("聚合推理服务使用情况失败: %s", exc)
        return usage
    tmap = _tenant_name_map({r.tenant_id for r in rows})
    seen_space_ids = {mid: set() for mid in ids}
    for r in rows:
        item = usage.get(r.model_id)
        if item is None:
            continue
        tname = tmap.get(r.tenant_id) or ""
        tkey = tenant_key(r.tenant_id)
        item["services"].append(
            {
                "id": r.id,
                "name": r.name,
                "tenant_id": r.tenant_id,
                "tenant_name": tname,
                "tenant_key": tkey,
                "num_gpus": r.model_num_gpus or 1,
            }
        )
        if r.tenant_id and r.tenant_id not in seen_space_ids[r.model_id]:
            seen_space_ids[r.model_id].add(r.tenant_id)
            item["spaces"].append(
                {
                    "tenant_id": r.tenant_id,
                    "tenant_name": tname,
                    "tenant_key": tkey,
                }
            )
    for item in usage.values():
        item["service_count"] = len(item["services"])
    return usage


def attach_infer_usage(items):
    """把 infer_usage 挂到 /mh/list 的分页 items 上(实例属性,配合 fields.Raw)。"""
    try:
        usage = collect_infer_usage([i.id for i in items])
    except Exception as exc:  # pragma: no cover
        logging.warning("attach_infer_usage 失败: %s", exc)
        return
    for item in items:
        item.infer_usage = usage.get(item.id)


def _workflow_ref_reasons(model):
    """工作流引用(按 id/名称/model_key 三值匹配,堵住存量守卫漏判)。"""
    target_ids = [str(model.id)]
    for v in (model.model_name, model.model_key):
        if v:
            target_ids.append(str(v))
    try:
        refs = (
            WorkflowRefer.query.filter(
                WorkflowRefer.target_type == "model",
                WorkflowRefer.target_id.in_(target_ids),
            ).all()
        )
    except Exception as exc:  # pragma: no cover
        logging.warning("查询工作流引用失败: %s", exc)
        return []
    return [
        "被应用(app_id={})引用".format(r.app_id) for r in refs
    ]


def _kb_ref_reasons(model):
    """知识库绑定(embedding/rerank 等通过 file_record.model_id 绑定)。"""
    target_ids = [str(model.id)]
    if model.model_name:
        target_ids.append(str(model.model_name))
    try:
        rows = (
            FileRecord.query.filter(
                FileRecord.file_use_model == "model",
                FileRecord.model_id.in_(target_ids),
            ).all()
        )
    except Exception as exc:  # pragma: no cover
        logging.warning("查询知识库绑定失败: %s", exc)
        return []
    kb_ids = {r.knowledge_base_id for r in rows if r.knowledge_base_id}
    if not kb_ids:
        return []
    names = set()
    try:
        kbs = KnowledgeBase.query.filter(KnowledgeBase.id.in_(kb_ids)).all()
        names = {kb.name for kb in kbs if kb.name}
    except Exception as exc:  # pragma: no cover
        logging.warning("查询知识库名称失败: %s", exc)
    if names:
        return ["被知识库引用:{}".format("、".join(sorted(names)))]
    return ["被 {} 个知识库文件引用".format(len(rows))]


def _child_reasons(model):
    """微调/派生子模型。"""
    try:
        children = (
            Lazymodel.query.filter(
                Lazymodel.parent_model_id == model.id,
                Lazymodel.deleted_flag == 0,
            ).all()
        )
    except Exception as exc:  # pragma: no cover
        logging.warning("查询子模型失败: %s", exc)
        return []
    if not children:
        return []
    names = "、".join(c.model_name for c in children)
    return ["存在派生/微调模型({}),请先删除它们".format(names)]


def _disk_size(model_path):
    if not model_path or not os.path.isdir(model_path):
        return 0
    try:
        return FileTools.get_dir_path_size(model_path) or 0
    except Exception as exc:  # pragma: no cover
        logging.warning("统计模型目录大小失败: %s", exc)
        return 0


def _check_model_path(model_path):
    """路径安全校验:必须位于 LAZYLLM_MODEL_PATH 子树内。

    Returns:
        tuple(bool, str, bool): (是否通过, realpath 或 '', 目录是否真实存在)。
        通过且目录不存在时(第二段为 ''),执行阶段只重置记录、跳过磁盘步骤。
    """
    if not model_path:
        return True, "", False
    root = os.getenv("LAZYLLM_MODEL_PATH")
    if not root:
        return False, "", os.path.isdir(model_path)
    root_real = os.path.realpath(root)
    real = os.path.realpath(model_path)
    if real == root_real or not real.startswith(root_real + os.sep):
        return False, "", os.path.isdir(model_path)
    return True, real, os.path.isdir(real)


def _status_reasons(model):
    """模型自身状态检查。"""
    status = model.model_status
    if status == ModelStatus.DOWNLOAD.value:
        return ["模型正在下载中,不可删除"]
    if status == ModelStatus.DELETING.value:
        return ["模型正在删除中,请稍候"]
    if status not in (ModelStatus.SUCCESS.value, ModelStatus.FAILED.value):
        return ["模型未下载到本地,无需删除"]
    return []


def collect_delete_reasons(model):
    """删除校验链(§5.2),返回 (reasons, usage)。

    reasons 为空表示允许删除。权限(管理员)不在链内,由接口层校验。
    """
    reasons = []
    reasons.extend(_status_reasons(model))
    usage = collect_infer_usage([model.id]).get(model.id, _empty_usage(model.id))
    for s in usage["services"]:
        tname = s.get("tenant_name") or s.get("tenant_key") or "未知空间"
        reasons.append(
            "推理服务「{}·{}」(id={})正引用该模型,请先在推理服务页删除".format(
                tname, s["name"], s["id"]
            )
        )
    reasons.extend(_workflow_ref_reasons(model))
    reasons.extend(_kb_ref_reasons(model))
    reasons.extend(_child_reasons(model))
    ok, _real, _exists = _check_model_path(model.model_path)
    if not ok:
        reasons.append("模型路径异常(不在受管目录内),禁止删除")
    return reasons, usage


def preview_delete(model):
    """删除预览:返回 allowed/reasons/usage/磁盘占用。"""
    reasons, usage = collect_delete_reasons(model)
    return {
        "allowed": len(reasons) == 0,
        "model_name": model.model_name,
        "builtin": bool(model.builtin_flag),
        "model_status": model.model_status,
        "disk_size": _disk_size(model.model_path),
        "usage": usage,
        "reasons": reasons,
    }


def _reset_downloaded_record(model_id):
    """把内置行重置回「未下载」态(删除本地副本语义)。"""
    model = Lazymodel.query.get(model_id)
    if model is None:
        return
    model.model_status = ModelStatus.START.value
    model.model_path = ""
    model.download_message = ""
    db.session.commit()


def _async_delete(app, model_id, real_path, prev_status, size, tenant_id):
    """后台删除(rename-then-rmtree),时序见设计文档 §5.3。

    rename 失败且目录确实存在时,状态回退到删除前并记录原因;
    rename 成功后记录立即重置(重新下载即刻可用),rmtree 尽力而为。
    """
    with app.app_context():
        db.session.remove()
        # 不在此处预取模型行:文件系统操作只依赖调用方传入的路径/大小,
        # 记录重置由 _reset_downloaded_record 自行按 id 重新查询
        renamed_path = None
        if real_path and os.path.isdir(real_path):
            renamed_path = "{}{}{}".format(
                real_path.rstrip(os.sep), DELETING_DIR_SUFFIX,
                datetime.now().strftime("%Y%m%d%H%M%S"),
            )
            try:
                os.rename(real_path, renamed_path)
            except FileNotFoundError:
                renamed_path = None  # 目录已消失,视作文件已删,直接重置
            except OSError as exc:
                logging.warning("删除模型改名失败(%s): %s", real_path, exc)
                model.model_status = prev_status
                model.download_message = "删除失败:{}".format(exc)
                db.session.commit()
                return
        _reset_downloaded_record(model_id)
        try:
            Tenant.restore_used_storage(tenant_id, size)
        except Exception as exc:  # pragma: no cover
            logging.warning("删除模型返还存储配额失败: %s", exc)
        if renamed_path:
            try:
                shutil.rmtree(renamed_path)
            except Exception as exc:
                logging.warning(
                    "清理模型残留目录失败(%s): %s;可执行 CLI mh-delete-cleanup 清理",
                    renamed_path, exc,
                )
                try:
                    shutil.rmtree(renamed_path, ignore_errors=True)
                except Exception:  # pragma: no cover
                    pass


def execute_delete(model, operator_id):
    """执行删除(同步段):复检校验链 → status=5 → 审计 → 起后台线程。

    Returns:
        dict: {"message": "删除中"}。
    Raises:
        CommonError: 校验链不通过(confirm 语义由接口层保证)。
    """
    # 延迟导入避免循环依赖(libs.http_exception 较轻,可直接顶部导;保持与服务层一致)
    from libs.http_exception import CommonError

    reasons, _usage = collect_delete_reasons(model)
    if reasons:
        raise CommonError("；".join(reasons))

    real_path = ""
    ok, real_path, _exists = _check_model_path(model.model_path)
    prev_status = model.model_status
    size = _disk_size(model.model_path)
    model.model_status = ModelStatus.DELETING.value
    model.download_message = ""
    db.session.commit()
    LogService().add(
        Module.MODEL_MANAGEMENT,
        Action.DELETE_MODEL,
        name=model.model_name,
        model_from=model.model_from if model.model_from else model.source_info,
        model_kind=model.model_kind,
        result="删除本地副本,大小 {:.2f}GB".format(size / (1024 ** 3)),
    )
    app = current_app._get_current_object()
    thread = Thread(
        target=_async_delete,
        args=(app, model.id, real_path, prev_status, size, model.tenant_id),
        daemon=True,
    )
    thread.start()
    return {"message": "删除中"}


def recover_stale_deleting(dry_run=False):
    """CLI 兜底:回退残留的 DELETING 行 + 清理 .deleting_* 残留目录。

    回退规则按磁盘实况判定(设计文档 §12):
    - LAZYLLM_MODEL_PATH/<model_name> 目录仍在 → 线程死于 rename 前,回 SUCCESS(3)
      并恢复 model_path;
    - 目录不在(已改名,删除已生效)→ 重置为 START(1) 并清 path。
    """
    summary = {"recovered": [], "cleaned_dirs": [], "errors": []}
    root = os.getenv("LAZYLLM_MODEL_PATH")
    stale = Lazymodel.query.filter_by(model_status=ModelStatus.DELETING.value).all()
    for model in stale:
        target = ""
        if root and model.model_name:
            target = os.path.join(root, model.model_name)
        if target and os.path.isdir(target):
            if not dry_run:
                model.model_status = ModelStatus.SUCCESS.value
                model.model_path = target
                model.download_message = ""
                db.session.commit()
            summary["recovered"].append(
                {"id": model.id, "model_name": model.model_name, "action": "restore_success"}
            )
        else:
            if not dry_run:
                model.model_status = ModelStatus.START.value
                model.model_path = ""
                model.download_message = ""
                db.session.commit()
            summary["recovered"].append(
                {"id": model.id, "model_name": model.model_name, "action": "reset_start"}
            )
    if root and os.path.isdir(root):
        for name in os.listdir(root):
            if DELETING_DIR_SUFFIX not in name:
                continue
            residue = os.path.join(root, name)
            if not os.path.isdir(residue):
                continue
            summary["cleaned_dirs"].append(residue)
            if not dry_run:
                try:
                    shutil.rmtree(residue)
                except Exception as exc:  # pragma: no cover
                    summary["errors"].append("{}: {}".format(residue, exc))
    return summary
