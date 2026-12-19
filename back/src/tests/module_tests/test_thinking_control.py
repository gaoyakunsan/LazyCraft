"""思考开关与对外 OpenAI 兼容 API 的纯逻辑单测。

覆盖: 模型思考元数据、三态开关到请求参数的映射、推理服务地址的运行时重解析、
cloud-service 的部署参数选型、对外 API 的服务路由与反代。
全部使用 mock, 不依赖 AMS / 数据库里的真实数据。
"""

import ast
import pathlib
import types

import pytest

from parts.app.node_run.node_infer import InferNode
from parts.app.node_run.thinking_adapter import (
    build_local_thinking_kwargs,
    build_online_thinking_kwargs,
)
from parts.models_hub.model_list import get_model_thinking_meta

# ---------------------------------------------------------------------------
# 模型思考元数据
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model_name, expected_type",
    [
        ("Qwen/Qwen3-14B", "toggle"),
        ("Qwen3-32B-AWQ", "toggle"),
        ("qwen3-14b", "toggle"),  # 大小写不敏感
        ("Qwen/Qwen3-235B-A22B", "toggle"),
        ("finetune-Qwen3-14B-xxx", "toggle"),  # 自建/微调模型按名称匹配
        ("Qwen/QwQ-32B", "always"),
        ("QwQ-32B-AWQ", "always"),
        ("deepseek-ai/DeepSeek-R1", "always"),
        ("deepseek-ai/DeepSeek-R1-Distill-Qwen-7B", "always"),
        ("DeepSeek-V3.1", "toggle"),
        ("deepseek-ai/DeepSeek-V3.2", "toggle"),
        ("deepseek-ai/DeepSeek-V3", "none"),
        ("deepseek-chat", "none"),
        ("Qwen/Qwen2.5-72B-Instruct", "none"),
        ("Qwen1.5-110B-Chat", "none"),
        # 不是对话 LLM, 不能被 qwen3 前缀规则误判成可开关
        ("Qwen/Qwen3-Embedding-8B", "none"),
        ("Qwen/Qwen3-Reranker-0.6B", "none"),
        ("Qwen/Qwen3-VL-8B-Instruct", "none"),
        ("Qwen/Qwen3-Omni-30B-A3B-Instruct", "none"),
        ("Qwen/Qwen3-Coder-480B-A35B-Instruct", "none"),
        ("", "none"),
        (None, "none"),
    ],
)
def test_get_model_thinking_meta_type(model_name, expected_type):
    assert get_model_thinking_meta(model_name)["type"] == expected_type


@pytest.mark.parametrize(
    "model_name, expected_kwarg",
    [
        ("Qwen/Qwen3-14B", "enable_thinking"),
        ("Qwen/QwQ-32B", None),
        ("DeepSeek-V3.2", "thinking"),
    ],
)
def test_get_model_thinking_meta_kwarg(model_name, expected_kwarg):
    assert get_model_thinking_meta(model_name)["kwarg"] == expected_kwarg


def test_get_model_thinking_meta_returns_copy():
    first = get_model_thinking_meta("Qwen/Qwen3-14B")
    first["type"] = "hacked"
    assert get_model_thinking_meta("Qwen/Qwen3-14B")["type"] == "toggle"


# ---------------------------------------------------------------------------
# 三态开关 -> 请求参数
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "enable_think, model_name, expected_local, expected_online",
    [
        # default: 不传参数, 跟随模型默认
        ("default", "Qwen/Qwen3-14B", {}, {}),
        (None, "Qwen/Qwen3-14B", {}, {}),
        # Qwen3: vLLM 用 chat_template_kwargs.enable_thinking, DashScope 用顶层 enable_thinking
        (
            "off",
            "Qwen/Qwen3-14B",
            {"chat_template_kwargs": {"enable_thinking": False}},
            {"enable_thinking": False},
        ),
        (
            "on",
            "Qwen/Qwen3-14B",
            {"chat_template_kwargs": {"enable_thinking": True}},
            {"enable_thinking": True},
        ),
        # DeepSeek-V3.x: 键名是 thinking, 在线是 thinking.type
        (
            "off",
            "DeepSeek-V3.1",
            {"chat_template_kwargs": {"thinking": False}},
            {"thinking": {"type": "disabled"}},
        ),
        (
            "on",
            "deepseek-ai/DeepSeek-V3.2",
            {"chat_template_kwargs": {"thinking": True}},
            {"thinking": {"type": "enabled"}},
        ),
        # 思考不可关的模型: 不传参数
        ("off", "Qwen/QwQ-32B", {}, {}),
        ("on", "deepseek-ai/DeepSeek-R1", {}, {}),
        # 不思考的模型: 即使开关残留 off 也不带参数(切换模型后的清理由请求侧兜底)
        ("off", "Qwen1.5-110B-Chat", {}, {}),
        ("off", "Qwen/Qwen3-Embedding-8B", {}, {}),
    ],
)
def test_build_thinking_kwargs(enable_think, model_name, expected_local, expected_online):
    assert build_local_thinking_kwargs(enable_think, model_name) == expected_local
    assert build_online_thinking_kwargs(enable_think, model_name) == expected_online


# ---------------------------------------------------------------------------
# 推理服务地址的运行时重解析
# ---------------------------------------------------------------------------


def _service(service_id, name=None, tenant_id="tenant-a", updated_time=None):
    return types.SimpleNamespace(
        id=service_id, name=name, tenant_id=tenant_id, updated_time=updated_time or service_id
    )


class _NodeStub:
    """只提供 get_data(), 用来直接调用 InferNode 上的解析方法。"""

    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data

    _infer_service_identity = InferNode._infer_service_identity
    _find_infer_service = InferNode._find_infer_service
    _resolve_infer_service_url = InferNode._resolve_infer_service_url


class _FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def get(self, pk):
        return next((row for row in self._rows if row.id == pk), None)

    def filter_by(self, **kwargs):
        return _FakeQuery(
            [row for row in self._rows if all(getattr(row, k, None) == v for k, v in kwargs.items())]
        )

    def order_by(self, *_args):
        return self

    def all(self):
        return sorted(self._rows, key=lambda row: row.updated_time, reverse=True)


def _install_fake_services(monkeypatch, rows):
    monkeypatch.setattr("parts.inferservice.model.InferModelService.query", _FakeQuery(rows))
    InferNode._URL_CACHE.clear()
    yield rows
    InferNode._URL_CACHE.clear()


@pytest.fixture
def infer_services(monkeypatch):
    yield from _install_fake_services(monkeypatch, [
        _service(1, "qwen3-14B-a", "tenant-a", updated_time=10),
        _service(2, "qwen3-14B-a", "tenant-b", updated_time=20),  # 别的空间的同名服务
        _service(3, "qwen3-14B-b", "tenant-b", updated_time=30),
    ])


@pytest.fixture
def one_service(monkeypatch):
    yield from _install_fake_services(monkeypatch, [_service(7, "qwen3-14B-a", "tenant-a")])


def test_find_service_by_service_id(infer_services):
    node = _NodeStub({"payload__service_id": 3, "payload__token": "tenant-b"})
    assert InferNode._find_infer_service(node).id == 3


def test_find_service_by_service_id_rejects_other_tenant(infer_services):
    # 节点记了所属空间, 服务 id 却指向别的空间: 不解析
    node = _NodeStub({"payload__service_id": 3, "payload__token": "tenant-a"})
    assert InferNode._find_infer_service(node) is None


def test_find_service_by_name_and_tenant(infer_services):
    node = _NodeStub({"payload__service_name": "qwen3-14B-a", "payload__token": "tenant-b"})
    assert InferNode._find_infer_service(node).id == 2


def test_find_service_ambiguous_without_tenant(infer_services):
    # 没有空间信息, 同名服务跨空间存在: 无法判定, 宁可不解析
    node = _NodeStub({"payload__service_name": "qwen3-14B-a"})
    assert InferNode._find_infer_service(node) is None


def test_find_service_without_identity(infer_services):
    # payload__jobid 存的是 AMS endpoint, 不是任务号, 不能用来反查
    node = _NodeStub({"payload__jobid": "http://127.0.0.1:39379/generate"})
    assert InferNode._find_infer_service(node) is None


def test_resolve_url_uses_live_endpoint(one_service, monkeypatch):
    calls = []

    class _InferService:
        def get_infer_model_service_by_id(self, service_id):
            calls.append(service_id)
            return {"url": "http://10.0.0.1:31234/v1/"}

    InferNode._URL_CACHE.clear()
    monkeypatch.setattr(
        "parts.inferservice.service.InferService", _InferService
    )
    node = _NodeStub({"payload__service_id": 7, "payload__url": "http://10.0.0.1:30000/generate"})
    assert InferNode._resolve_infer_service_url(node) == "http://10.0.0.1:31234/v1/"
    # 短缓存: 同一次运行里节点被多次实例化时不再重复请求 AMS
    InferNode._resolve_infer_service_url(node)
    assert calls == [7]
    InferNode._URL_CACHE.clear()


def test_resolve_url_falls_back_when_ams_fails(one_service, monkeypatch):
    class _InferService:
        def get_infer_model_service_by_id(self, service_id):
            raise KeyError("service_name_ams")

    InferNode._URL_CACHE.clear()
    monkeypatch.setattr("parts.inferservice.service.InferService", _InferService)
    node = _NodeStub({"payload__service_id": 7, "payload__url": "http://10.0.0.1:30000/generate"})
    assert InferNode._resolve_infer_service_url(node) is None
    InferNode._URL_CACHE.clear()


def test_resolve_url_returns_none_when_db_query_fails(monkeypatch):
    # 没有应用上下文 / 数据库异常: 按解析不到处理, 节点构建不受影响
    class _BrokenQuery:
        def get(self, pk):
            raise RuntimeError("Working outside of application context.")

    monkeypatch.setattr("parts.inferservice.model.InferModelService.query", _BrokenQuery())

    def _boom():
        raise AssertionError("should not query AMS")

    monkeypatch.setattr("parts.inferservice.service.InferService", _boom)
    node = _NodeStub({"payload__service_id": 7, "payload__url": "http://10.0.0.1:30000/generate"})
    assert InferNode._resolve_infer_service_url(node) is None


def test_resolve_url_skips_ams_without_identity(one_service, monkeypatch):
    def _boom():
        raise AssertionError("should not query AMS")

    monkeypatch.setattr("parts.inferservice.service.InferService", _boom)
    node = _NodeStub({"payload__url": "http://10.0.0.1:30000/generate"})
    assert InferNode._resolve_infer_service_url(node) is None


# ---------------------------------------------------------------------------
# cloud-service 部署参数(serve.py 依赖 lazyllm / fastapi, 只抽取两个纯函数执行)
# ---------------------------------------------------------------------------

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_SERVE_PY = _REPO_ROOT / "cloud-service" / "lazyllm" / "tools" / "infer_service" / "serve.py"


def _load_serve_helpers():
    if not _SERVE_PY.exists():  # 镜像里只有 back/src, 没有仓库其余目录
        pytest.skip("cloud-service 源码不在当前环境")
    namespace = {"os": __import__("os")}
    tree = ast.parse(_SERVE_PY.read_text(encoding="utf-8"))
    wanted = {"_infer_openai_enabled", "_reasoning_parser_for"}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            exec(compile(ast.Module([node], []), str(_SERVE_PY), "exec"), namespace)
    missing = wanted - set(namespace)
    assert not missing, f"serve.py 缺少函数: {missing}"
    return namespace


@pytest.mark.parametrize("env, expected", [(None, True), ("1", True), ("0", False), ("false", False), ("OFF", False)])
def test_infer_openai_enabled(env, expected, monkeypatch):
    helpers = _load_serve_helpers()
    if env is None:
        monkeypatch.delenv("LAZYLLM_INFER_OPENAI_API", raising=False)
    else:
        monkeypatch.setenv("LAZYLLM_INFER_OPENAI_API", env)
    assert helpers["_infer_openai_enabled"]() is expected


@pytest.mark.parametrize(
    "model_name, expected",
    [
        ("Qwen/Qwen3-14B", "qwen3"),
        ("Qwen/Qwen3-235B-A22B", "qwen3"),
        ("Qwen/QwQ-32B", "qwen3"),
        ("deepseek-ai/DeepSeek-R1-Distill-Qwen-7B", "deepseek_r1"),
        ("DeepSeek-V3.1", "deepseek_r1"),
        ("DeepSeek-V3.2", "deepseek_r1"),
        ("deepseek-ai/DeepSeek-V3", None),
        ("Qwen1.5-110B-Chat", None),
        # 不是对话 LLM: 不加 --reasoning-parser, 否则对应的部署器起不来
        ("Qwen/Qwen3-Embedding-0.6B", None),
        ("Qwen/Qwen3-Reranker-8B", None),
        ("Qwen/Qwen3-VL-8B-Instruct", None),
        ("Qwen/Qwen3-Omni-30B-A3B-Instruct", None),
        (None, None),
    ],
)
def test_reasoning_parser_for(model_name, expected):
    assert _load_serve_helpers()["_reasoning_parser_for"](model_name) == expected


# ---------------------------------------------------------------------------
# 对外 OpenAI 兼容 API: 服务路由与反代
# ---------------------------------------------------------------------------


@pytest.fixture
def openai_api():
    try:
        from parts.inferservice import openai_api as module
    except Exception as e:  # pragma: no cover - 依赖齐全的环境里不会走到
        pytest.skip(f"openai_api 依赖未就绪: {e}")
    return module


class _CommonError(Exception):
    """模拟 libs.http_exception.CommonError: str() 带状态码前缀, description 是纯描述。"""

    description = "API Key不存在"

    def __str__(self):
        return f"400 Bad Request: {self.description}"


def test_auth_error_message_has_no_status_prefix(openai_api, monkeypatch):
    from flask import Flask

    class _DeadKeyService:
        @staticmethod
        def check_api_key(api_key):
            raise _CommonError()

    monkeypatch.setattr(openai_api.ApikeyService, "check_api_key", _DeadKeyService.check_api_key)
    with Flask("openai_api_test").test_request_context(
        headers={"Authorization": "Bearer wrong-key"}
    ):
        account, info, error = openai_api._authenticate_by_api_key()
    assert account is None and info is None
    body, status = error
    assert status == 401
    assert body["error"] == {
        "message": "API Key不存在",
        "type": "authentication_error",
        "code": "invalid_api_key",
    }


class _FakeUpstream:
    """模拟 requests 的流式响应。"""

    def __init__(self, chunks, status_code=200):
        self._chunks, self.status_code, self.closed = chunks, status_code, False

    def iter_content(self, chunk_size=None):
        yield from self._chunks

    def close(self):
        self.closed = True


def _chat_app(body):
    from flask import Flask

    app = Flask("openai_api_test")
    return app, app.test_request_context(json=body)


def _stub_routing(monkeypatch, openai_api, base_url="http://10.0.0.1:30001/v1/"):
    monkeypatch.setattr(
        openai_api, "_authenticate_by_api_key",
        lambda: (types.SimpleNamespace(current_tenant_id="tenant"), types.SimpleNamespace(user_id="u"), None),
    )
    monkeypatch.setattr(openai_api, "_resolve_chat_service", lambda tenant, model: (base_url, None))


def test_chat_completions_stream_is_passed_through_chunk_by_chunk(openai_api, monkeypatch):
    seen = {}

    def _post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return _FakeUpstream([
            b'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n',
            b"data: [DONE]\n\n",
        ])

    monkeypatch.setattr(openai_api.requests, "post", _post)
    _stub_routing(monkeypatch, openai_api)
    app, ctx = _chat_app({
        "model": "Qwen/Qwen3-14B",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
        "stream_options": {"include_usage": True},
    })
    with ctx:
        resp = openai_api.OpenAIChatCompletionsApi().post()
        assert isinstance(resp, openai_api.Response)
        assert resp.status_code == 200
        assert resp.mimetype == "text/event-stream"
        assert resp.headers["X-Accel-Buffering"] == "no"
        body = b"".join(resp.response)
    assert body.count(b"data: ") == 3  # 原样逐块透传, 不重新拼装
    assert b"[DONE]" in body
    assert seen["url"] == "http://10.0.0.1:30001/v1/chat/completions"
    assert seen["stream"] is True
    assert seen["json"]["stream"] is True
    assert seen["json"]["stream_options"] == {"include_usage": True}
    assert seen["json"]["model"] == "lazyllm"


def test_chat_completions_non_stream_returns_upstream_json(openai_api, monkeypatch):
    class _Upstream:
        status_code = 200

        @staticmethod
        def json():
            return {"model": "lazyllm", "choices": [{"message": {"content": "hi"}}]}

    monkeypatch.setattr(openai_api.requests, "post", lambda *a, **kw: _Upstream())
    _stub_routing(monkeypatch, openai_api)
    app, ctx = _chat_app({"model": "Qwen/Qwen3-14B", "messages": [{"role": "user", "content": "hi"}]})
    with ctx:
        result = openai_api.OpenAIChatCompletionsApi().post()
    assert isinstance(result, dict)  # 200: 直接返回上游 JSON(Flask-RESTful 以 200 序列化)
    assert result["model"] == "Qwen/Qwen3-14B"
    assert result["choices"][0]["message"]["content"] == "hi"


def test_chat_completions_surfaces_routing_errors(openai_api, monkeypatch):
    _stub_routing(monkeypatch, openai_api)
    monkeypatch.setattr(
        openai_api, "_resolve_chat_service",
        lambda tenant, model: (None, openai_api._openai_error("nope", code="model_not_found", status=404)),
    )
    app, ctx = _chat_app({"model": "nope", "messages": [{"role": "user", "content": "hi"}], "stream": True})
    with ctx:
        body, status = openai_api.OpenAIChatCompletionsApi().post()
    assert status == 404
    assert body["error"]["code"] == "model_not_found"


def test_chat_completions_validates_params_in_openai_format(openai_api, monkeypatch):
    _stub_routing(monkeypatch, openai_api)
    app, ctx = _chat_app({"model": "Qwen/Qwen3-14B"})  # 缺 messages
    with ctx:
        body, status = openai_api.OpenAIChatCompletionsApi().post()
    assert status == 400
    assert body["error"]["type"] == "invalid_request_error"
    assert "messages" in body["error"]["message"]


def test_chat_completions_unexpected_error_is_openai_formatted(openai_api, monkeypatch):
    def _boom(*a, **kw):
        raise RuntimeError("upstream exploded")

    _stub_routing(monkeypatch, openai_api)
    monkeypatch.setattr(openai_api, "_resolve_chat_service", _boom)
    app, ctx = _chat_app({"model": "Qwen/Qwen3-14B", "messages": []})
    with ctx:
        body, status = openai_api.OpenAIChatCompletionsApi().post()
    assert status == 500
    assert body["error"]["type"] == "server_error"


def _service_stub(service_id):
    return types.SimpleNamespace(id=service_id, created_time=None)


def test_chat_candidates_filter_started_chat_models(openai_api, monkeypatch):
    rows = [
        (_service_stub(3), types.SimpleNamespace(model_name="Qwen/Qwen3-14B")),
        (_service_stub(2), types.SimpleNamespace(model_name="Qwen/Qwen3-14B")),
        (_service_stub(1), types.SimpleNamespace(model_name="bge-m3")),
    ]
    monkeypatch.setattr(openai_api, "_started_chat_services", lambda tenant: rows)
    # 精确匹配优先, 最新创建的在前; 去掉厂商前缀也能命中
    assert [s.id for s, _ in openai_api._chat_service_candidates("t", "qwen/qwen3-14b")] == [3, 2]
    assert [s.id for s, _ in openai_api._chat_service_candidates("t", "Qwen3-14B")] == [3, 2]
    assert openai_api._chat_service_candidates("t", "unknown-model") == []
    assert openai_api._chat_service_candidates("t", "") == []


def test_resolve_chat_service_falls_back_to_older_instance(openai_api, monkeypatch):
    candidates = [(_service_stub(3), None), (_service_stub(2), None), (_service_stub(1), None)]
    endpoints = {
        3: (None, openai_api._REASON_UNAVAILABLE),  # 最新实例没起来
        2: ("http://10.0.0.1:30001/v1/", None),
        1: ("http://10.0.0.1:30000/v1/", None),
    }
    monkeypatch.setattr(openai_api, "_chat_service_candidates", lambda tenant, model: candidates)
    monkeypatch.setattr(openai_api, "_resolve_vllm_base_url", lambda service: endpoints[service.id])

    base_url, error = openai_api._resolve_chat_service("tenant", "Qwen/Qwen3-14B")
    assert base_url == "http://10.0.0.1:30001/v1/"
    assert error is None


def test_resolve_chat_service_legacy(openai_api, monkeypatch):
    candidates = [(_service_stub(3), None)]
    monkeypatch.setattr(openai_api, "_chat_service_candidates", lambda tenant, model: candidates)
    monkeypatch.setattr(
        openai_api, "_resolve_vllm_base_url", lambda service: (None, openai_api._REASON_LEGACY)
    )

    base_url, error = openai_api._resolve_chat_service("tenant", "Qwen/Qwen3-14B")
    assert base_url is None
    body, status = error
    assert status == 503
    assert body["error"]["code"] == "service_not_ready"
    assert "restart" in body["error"]["message"]


def test_resolve_chat_service_not_ready(openai_api, monkeypatch):
    candidates = [(_service_stub(3), None)]
    monkeypatch.setattr(openai_api, "_chat_service_candidates", lambda tenant, model: candidates)
    monkeypatch.setattr(
        openai_api, "_resolve_vllm_base_url", lambda service: (None, openai_api._REASON_UNAVAILABLE)
    )

    _, error = openai_api._resolve_chat_service("tenant", "Qwen/Qwen3-14B")
    assert error[1] == 503


def test_resolve_chat_service_unknown_model(openai_api, monkeypatch):
    monkeypatch.setattr(openai_api, "_chat_service_candidates", lambda tenant, model: [])
    _, error = openai_api._resolve_chat_service("tenant", "no-such-model")
    body, status = error
    assert status == 404
    assert body["error"]["code"] == "model_not_found"


def test_proxy_rewrites_model_and_restores_it(openai_api, monkeypatch):
    seen = {}

    class _Response:
        status_code = 200

        @staticmethod
        def json():
            return {"model": "lazyllm", "choices": [{"message": {"content": "hi"}}]}

    def _post(url, **kwargs):
        seen.update(url=url, **kwargs)
        return _Response()

    monkeypatch.setattr(openai_api.requests, "post", _post)
    body = {
        "model": "Qwen/Qwen3-14B",
        "messages": [{"role": "user", "content": "你好"}],
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    data, status = openai_api._proxy_chat_completions(
        "http://10.0.0.1:30001/v1/", body, "Qwen/Qwen3-14B", False
    )
    assert status == 200
    assert seen["url"] == "http://10.0.0.1:30001/v1/chat/completions"
    # vLLM 以 served-model-name 启动, 请求体里的 model 重写成 lazyllm, 其余参数原样透传
    assert seen["json"]["model"] == "lazyllm"
    assert seen["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    # 对外响应里的 model 恢复成调用方传的名字
    assert data["model"] == "Qwen/Qwen3-14B"
    # 入参不被修改
    assert body["model"] == "Qwen/Qwen3-14B"
