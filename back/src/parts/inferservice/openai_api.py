# Copyright (c) 2025 SenseTime. All Rights Reserved.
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

"""对外提供标准 OpenAI 兼容 API。

推理服务 Ready 后, 外部系统可通过
``POST /openai/v1/chat/completions`` 以 OpenAI 规范(含流式)调用平台内
推理服务。vLLM 随机端口不对外发布(方案事实#6), 因此由 back 鉴权后反代;
鉴权复用 ApikeyService 的 key 生命周期与租户绑定(方案 D3-2 方案①)。

请求与错误体均为 OpenAI 格式 ``{"error": {"message", "type", "code"}}``。
"""

import logging
import time

import requests
from flask import Response, request, stream_with_context
from flask_login import current_user
from flask_restful import reqparse
from sqlalchemy import func
from werkzeug.exceptions import HTTPException

from core.account_manager import AccountService
from core.restful import Resource
from libs.login import login_required
from parts.apikey.apikey_service import ApikeyService
from parts.inferservice.model import InferModelService, InferModelServiceGroup
from parts.inferservice.service import InferService
from parts.models_hub.model_list import get_model_thinking_meta
from parts.urls import api
from utils.util_database import db

LOG = logging.getLogger(__name__)

# vLLM 以 --served-model-name lazyllm 启动, 转发时请求体里的 model 必须重写成它
SERVED_MODEL_NAME = "lazyllm"
OPENAI_COMPLETIONS_PATH = "/openai/v1/chat/completions"
CHAT_MODEL_TYPE = "localllm"  # 推理服务组 model_type, 只有对话模型能走 chat/completions

_REASON_UNAVAILABLE = "unavailable"  # 服务没起来 / AMS 查不到
_REASON_LEGACY = "legacy"  # 服务在跑, 但仍是 legacy /generate 部署


def _openai_error(message, err_type="invalid_request_error", code=None, status=400):
    return {"error": {"message": message, "type": err_type, "code": code}}, status


def _auth_error(message):
    return _openai_error(
        message, err_type="authentication_error", code="invalid_api_key", status=401
    )


def _authenticate_by_api_key():
    """校验 Bearer API Key, 返回 (account, api_key_info, error); 出错时 error 为 OpenAI 错误元组。"""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header or " " not in auth_header:
        return None, None, _auth_error(
            "Invalid Authorization header. Expected 'Bearer <api-key>' format."
        )
    auth_scheme, auth_token = auth_header.split(None, 1)
    if auth_scheme.lower() != "bearer":
        return None, None, _auth_error(
            "Invalid Authorization header. Expected 'Bearer <api-key>' format."
        )
    try:
        api_key_info = ApikeyService.check_api_key(auth_token.strip())
        account = AccountService.load_user(api_key_info.user_id)
    except Exception as e:
        # CommonError 的 str() 形如 "400 Bad Request: API Key不存在", 对外只给描述部分
        return None, None, _auth_error(str(getattr(e, "description", None) or e).strip())
    if account.current_tenant_id not in (api_key_info.tenant_id or "").split(","):
        return None, None, _auth_error("API key does not belong to the current workspace.")
    return account, api_key_info, None


def _started_chat_services(tenant_id):
    """租户内启动过的对话模型服务, 最新创建的在前。

    只取 gid 非空的记录: 停止服务时 gid 会被清空, 这类记录没有 endpoint,
    既不该被路由, 也不能拿去向 AMS 查询(会因缺 service_name_ams 抛错)。
    """
    return (
        db.session.query(InferModelService, InferModelServiceGroup)
        .join(InferModelServiceGroup, InferModelService.group_id == InferModelServiceGroup.id)
        .filter(
            InferModelService.tenant_id == tenant_id,
            func.lower(InferModelServiceGroup.model_type) == CHAT_MODEL_TYPE,
            InferModelService.gid.isnot(None),
            InferModelService.gid != "",
        )
        .order_by(InferModelService.created_time.desc(), InferModelService.id.desc())
        .all()
    )


def _chat_service_candidates(tenant_id, model_name):
    """按 model 名筛选候选服务: 服务组模型名精确匹配优先, 其次按去掉厂商前缀后的名字匹配。

    对外的 model 名就是服务组模型名(租户内唯一), 微调模型与基础模型是不同的组, 不会串。
    """
    wanted = (model_name or "").strip().lower()
    if not wanted:
        return []
    wanted_base = wanted.split("/")[-1]
    rows = _started_chat_services(tenant_id)
    exact = [
        row for row in rows if str(row[1].model_name or "").strip().lower() == wanted
    ]
    if exact:
        return exact
    return [
        row
        for row in rows
        if str(row[1].model_name or "").strip().lower().split("/")[-1] == wanted_base
    ]


def _resolve_vllm_base_url(service):
    """解析服务当前的 OpenAI base url(http://host[:port]/v1/), 失败返回 (None, reason)。"""
    try:
        info = InferService().get_infer_model_service_by_id(service.id) or {}
    except Exception as e:
        LOG.warning(f"openai api: query service {service.id} status failed: {e}")
        return None, _REASON_UNAVAILABLE
    url = info.get("url") or ""
    if not url:
        return None, _REASON_UNAVAILABLE
    if not url.endswith("/v1/"):
        return None, _REASON_LEGACY
    return url, None


def _resolve_chat_service(tenant_id, model_name):
    """按 model 名定位一个可用的推理服务, 返回 (base_url, error), 二者必有一个为 None。

    同名多实例时取最新的; 最新的没就绪(或仍是 legacy 部署)则顺延看旧的,
    全部不可用才报错。
    """
    candidates = _chat_service_candidates(tenant_id, model_name)
    if not candidates:
        return None, _openai_error(
            f"The model '{(model_name or '').strip()}' does not exist or has no started "
            "inference service in this workspace.",
            code="model_not_found",
            status=404,
        )
    reasons = []
    for service, _group in candidates:
        base_url, reason = _resolve_vllm_base_url(service)
        if base_url:
            return base_url, None
        reasons.append(reason)
    if _REASON_LEGACY in reasons:
        # 衔接前端「API 调用」面板: 存量 legacy 服务重启一次即切到 OpenAI 格式
        message = (
            "Inference service is running in legacy mode. "
            "Please restart it once to enable the OpenAI-compatible endpoint."
        )
    else:
        message = "Inference service is not ready yet. Please retry later."
    return None, _openai_error(
        message, err_type="service_unavailable", code="service_not_ready", status=503
    )


def _proxy_chat_completions(base_url, body, requested_model, stream):
    """反代 vLLM /v1/chat/completions, vLLM 侧 model 固定为 served-model-name, 其余请求体原样透传。

    统一返回 (payload, status): 非流式 payload 是 dict(上游响应, model 恢复成调用方传的名字);
    流式 payload 是逐块透传上游 SSE 的 Flask Response。
    """
    payload = dict(body)
    payload["model"] = SERVED_MODEL_NAME
    upstream = requests.post(
        base_url + "chat/completions",
        json=payload,
        stream=stream,
        headers={"Content-Type": "application/json"},
        proxies={"http": None, "https": None},
        timeout=(10, 600),
    )

    if not stream:
        if upstream.status_code != 200:
            return _openai_error(
                f"Upstream inference service error: {upstream.text[:500]}",
                err_type="upstream_error",
                code="upstream_error",
                status=502,
            )
        try:
            data = upstream.json()
        except ValueError:
            return _openai_error(
                "Upstream returned invalid JSON.",
                err_type="upstream_error",
                code="upstream_error",
                status=502,
            )
        if isinstance(data, dict):
            data["model"] = requested_model
        return data, 200

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=None):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    resp = Response(
        stream_with_context(generate()),
        status=upstream.status_code,
        mimetype="text/event-stream",
    )
    resp.headers["Cache-Control"] = "no-cache"
    # nginx 见到该头会关闭对该响应的代理缓冲, 保证 SSE 逐块到达
    resp.headers["X-Accel-Buffering"] = "no"
    return resp, upstream.status_code


def _error_message(exc):
    """把 reqparse / JSON 解码的校验异常整理成一句话。"""
    message = (getattr(exc, "data", None) or {}).get("message") or getattr(
        exc, "description", None
    )
    if isinstance(message, dict):
        message = "; ".join(f"{key}: {value}" for key, value in message.items())
    return str(message) if message else "Invalid request."


class OpenAIChatCompletionsApi(Resource):
    """POST /openai/v1/chat/completions"""

    def post(self):
        # 这组端点面向 OpenAI SDK / 外部系统, 任何错误都要保持 OpenAI 错误体;
        # 平台默认的统一错误处理({code, message})只服务自家前端。
        try:
            return self._post()
        except HTTPException as e:
            return _openai_error(
                _error_message(e), code="invalid_param", status=e.code or 400
            )
        except Exception:
            LOG.exception("openai api: chat completions failed")
            return _openai_error(
                "Internal server error.",
                err_type="server_error",
                code="internal_error",
                status=500,
            )

    def _post(self):
        started = time.time()
        account, api_key_info, auth_error = _authenticate_by_api_key()
        if auth_error:
            return auth_error

        parser = reqparse.RequestParser()
        parser.add_argument("model", type=str, required=True, location="json")
        parser.add_argument("messages", type=list, required=True, location="json")
        parser.add_argument("stream", type=bool, required=False, default=False, location="json")
        args = parser.parse_args()

        requested_model = (args["model"] or "").strip()
        stream = bool(args["stream"])
        tenant_id = account.current_tenant_id

        base_url, error = _resolve_chat_service(tenant_id, requested_model)
        if error:
            return error

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _openai_error("Invalid or empty JSON request body.", code="invalid_json")

        LOG.info(
            f"openai api proxy: model={requested_model} base_url={base_url} "
            f"stream={stream} user={api_key_info.user_id} resolve_cost={time.time() - started:.3f}s"
        )
        try:
            data, status = _proxy_chat_completions(base_url, body, requested_model, stream)
        except requests.RequestException as e:
            return _openai_error(
                f"Failed to reach inference service: {e}",
                err_type="upstream_error",
                code="upstream_unreachable",
                status=502,
            )
        # 流式: data 是 Response(上游非 200 时也原样透传状态码与错误体); 非流式: (dict, 200) 或错误元组
        if not isinstance(data, Response) and status != 200:
            return data, status
        return data


class OpenAIModelsApi(Resource):
    """GET /openai/v1/models: 返回当前 key 所属空间内启动过的对话模型。"""

    def get(self):
        account, _, auth_error = _authenticate_by_api_key()
        if auth_error:
            return auth_error
        try:
            rows = _started_chat_services(account.current_tenant_id)
        except Exception:
            LOG.exception("openai api: list models failed")
            return _openai_error(
                "Internal server error.",
                err_type="server_error",
                code="internal_error",
                status=500,
            )
        seen, data = set(), []
        for service, group in rows:
            name = str(group.model_name or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            data.append(
                {
                    "id": name,
                    "object": "model",
                    "created": (
                        int(service.created_time.timestamp()) if service.created_time else 0
                    ),
                    "owned_by": "lazycraft",
                }
            )
        return {"object": "list", "data": data}


class OpenApiInfoApi(Resource):
    """GET /infer-service/<service_id>/openapi-info: 前端「API 调用」面板数据源。

    只返回对外展示信息, 不暴露内网 endpoint。
    """

    @login_required
    def get(self, service_id):
        service = InferModelService.query.get(service_id)
        if (
            not service
            or service.tenant_id != getattr(current_user, "current_tenant_id", None)
        ):
            return {"code": 404, "message": "Service not found", "result": None}

        group = service.group
        # 对外 model 名 = 服务组模型名, 与 chat/completions 的路由口径一致
        model_name = str(group.model_name or "").strip() if group else ""
        url, status = "", ""
        try:
            info = InferService().get_infer_model_service_by_id(service.id) or {}
            url = info.get("url") or ""
            if service.gid:
                _, status, _ = InferService().ams_get_service_status(service.gid)
        except Exception as e:
            LOG.warning(f"openapi-info: query service {service.id} failed: {e}")
        return {
            "code": 200,
            "result": {
                # 只有以 OpenAI server 部署(/v1/ 结尾)的服务才能对外调用
                "enabled": bool(url) and url.endswith("/v1/"),
                "status": status or "Unknown",
                "path": OPENAI_COMPLETIONS_PATH,
                "model_name": model_name,
                "thinking": get_model_thinking_meta(model_name),
            },
        }


api.add_resource(OpenAIChatCompletionsApi, "/openai/v1/chat/completions")
api.add_resource(OpenAIModelsApi, "/openai/v1/models")
api.add_resource(OpenApiInfoApi, "/infer-service/<int:service_id>/openapi-info")
