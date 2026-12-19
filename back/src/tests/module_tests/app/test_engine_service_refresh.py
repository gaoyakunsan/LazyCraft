"""推理服务地址漂移自愈的单测: 引擎每次运行前校验服务地址, 变了就重建。

背景: 画布节点里的 payload__url 只是选服务时的快照, vLLM 每次重启端口都会变。
节点在构建引擎时按服务身份重新解析地址(见 test_thinking_control.py); 这里覆盖的是
「引擎已经建好之后服务才重启」的场景 —— 已发布应用、调试中的画布都不能靠重新构建节点兜底。
"""

import logging
import types

import pytest

from parts.app.node_run import engine_executor, node_infer
from parts.app.node_run.engine_executor import EngineExecutor

IDENTITY = {
    "payload__service_id": 7,
    "payload__service_name": "qwen3-14B",
    "payload__token": "tenant-a",
}
GRAPH = {
    "nodes": [
        {"id": "start"},
        {"id": "llm", node_infer.INFER_SERVICE_KEY: IDENTITY, "args": {"url": "http://host:0/v1/", "type": "local"}},
    ],
    "edges": [],
    "resources": [],
}


@pytest.fixture(autouse=True)
def clean_registry():
    engine_executor._ENGINE_SERVICE_SNAPSHOTS.clear()
    yield
    engine_executor._ENGINE_SERVICE_SNAPSHOTS.clear()


def _resolve_to(monkeypatch, url):
    monkeypatch.setattr(engine_executor, "resolve_infer_service_url", lambda identity: url)


def _executor(monkeypatch, running=True):
    """模拟一次请求里的执行器: 不经过 __init__(会初始化 LightEngine), 只装上被用到的方法。"""
    executor = EngineExecutor.__new__(EngineExecutor)
    executor._engine_id = "draft-app"
    executor._logger = logging.getLogger("test")
    executor.started, executor.released, executor.running = [], [], running
    monkeypatch.setattr(executor, "is_engine_running", lambda: executor.running)
    monkeypatch.setattr(executor, "start_engine", lambda graph_data: executor.started.append(graph_data))
    return executor


def _start_engine(monkeypatch, executor, url):
    """走真实的 start_engine, 引擎 / 数据库连接用桩替换。"""
    _resolve_to(monkeypatch, url)

    class _Engine:
        _nodes = {"llm": "stale-module-from-another-engine", "other-llm": "untouched"}
        started_with = None

        def start(self, **kwargs):
            _Engine.started_with = kwargs

    executor._engine = _Engine()
    executor.running = False  # 启动前旧引擎不在跑
    monkeypatch.setattr(executor, "_setup_database_connection", lambda: None)
    # _executor 把实例上的 start_engine 换成了记录用的桩, 这里要走真实实现
    return EngineExecutor.start_engine(executor, GRAPH)


# ---------------------------------------------------------------------------
# 服务身份
# ---------------------------------------------------------------------------


def test_infer_service_identity():
    assert node_infer.infer_service_identity({"payload__service_id": 7}) == {
        "payload__service_id": 7,
        "payload__service_name": None,
        "payload__token": None,
    }
    assert node_infer.infer_service_identity({"payload__service_name": "qwen3-14B"})["payload__service_name"]
    # payload__jobid 存的是 AMS endpoint, 不是身份
    assert node_infer.infer_service_identity({"payload__jobid": "http://host:1/generate"}) is None
    assert node_infer.infer_service_identity(None) is None


def test_llm_node_dict_carries_service_identity():
    """推理服务 LLM 节点的引擎描述里要带服务身份, 执行器才知道该校验哪个服务。"""
    from parts.app.node_run.node_infer import LLMNode

    node = LLMNode.__new__(LLMNode)
    node.get_data = lambda: dict(IDENTITY, payload__model_source="inference_service")
    node.use_history, node.prompt, node.buildin_history, node.stream = False, "", [], True
    node.input_keys, node.hyperparameter, node.jobid, node.model_source = ["query"], {}, None, None
    node.temperature, node.top_p, node.max_tokens, node.enable_think = 0.8, 0.7, 512, "default"
    node.base_model = "Qwen/Qwen3-14B"
    result = {"id": "llm", "kind": "LLM", "args": {}, "hyperparameter": {}}
    LLMNode._to_dict(node, result)
    assert result[node_infer.INFER_SERVICE_KEY] == IDENTITY

    # 在线模型节点不带服务身份
    node.get_data = lambda: {"payload__model_source": "online_model"}
    result = {"id": "llm", "kind": "LLM", "args": {}, "hyperparameter": {}}
    LLMNode._to_dict(node, result)
    assert node_infer.INFER_SERVICE_KEY not in result


def test_url_resolution_helpers_are_shared_with_node_methods(monkeypatch):
    """节点方法与模块级函数共用同一份逻辑与缓存。"""
    calls = []

    class _InferService:
        def get_infer_model_service_by_id(self, service_id):
            calls.append(service_id)
            return {"url": "http://host:5/v1/"}

    class _Query:
        def get(self, pk):
            return types.SimpleNamespace(id=7, name="qwen3-14B", tenant_id="tenant-a", updated_time=1) if pk == 7 else None

    node_infer._URL_CACHE.clear()
    monkeypatch.setattr("parts.inferservice.model.InferModelService.query", _Query())
    monkeypatch.setattr("parts.inferservice.service.InferService", _InferService)

    class _Node:
        def get_data(self):
            return dict(IDENTITY)

        _infer_service_identity = node_infer.InferNode._infer_service_identity
        _resolve_infer_service_url = node_infer.InferNode._resolve_infer_service_url

    assert node_infer.resolve_infer_service_url(IDENTITY) == "http://host:5/v1/"
    assert _Node()._resolve_infer_service_url() == "http://host:5/v1/"
    assert calls == [7]  # 第二次命中短缓存
    node_infer._URL_CACHE.clear()


# ---------------------------------------------------------------------------
# 引擎启动 / 运行前的地址校验
# ---------------------------------------------------------------------------


def test_collect_service_urls_skips_unresolvable(monkeypatch):
    _resolve_to(monkeypatch, "http://host:2/v1/")
    assert EngineExecutor._collect_service_urls(GRAPH["nodes"]) == {"llm": "http://host:2/v1/"}
    # AMS 不可达 / 服务已删除: 解析不到的节点不计入, 不会触发重建
    _resolve_to(monkeypatch, None)
    assert EngineExecutor._collect_service_urls(GRAPH["nodes"]) == {}


def test_start_engine_evicts_stale_cached_nodes_and_records_urls(monkeypatch):
    executor = _executor(monkeypatch)
    assert _start_engine(monkeypatch, executor, "http://host:1/v1/") == "draft-app"
    engine = executor._engine
    # 只清掉绑定推理服务的节点, 其他节点的缓存不动
    assert "llm" not in engine._nodes and engine._nodes["other-llm"] == "untouched"
    assert engine.started_with["nodes"] is GRAPH["nodes"]
    record = engine_executor._ENGINE_SERVICE_SNAPSHOTS["draft-app"]
    assert record["service_urls"] == {"llm": "http://host:1/v1/"}
    assert record["graph_data"] is GRAPH


def test_next_request_rebuilds_when_endpoint_moved(monkeypatch):
    """执行器是每次请求新建的, 地址快照必须跨请求生效。"""
    _start_engine(monkeypatch, _executor(monkeypatch), "http://host:1/v1/")
    later_request = _executor(monkeypatch)  # 另一次请求里的新执行器, 同一个引擎 id
    _resolve_to(monkeypatch, "http://host:2/v1/")
    later_request._rebuild_if_service_moved()
    assert len(later_request.started) == 1
    rebuilt = later_request.started[0]
    llm_node = next(n for n in rebuilt["nodes"] if n["id"] == "llm")
    assert llm_node["args"]["url"] == "http://host:2/v1/"
    # 其余节点与原记录保持不变, 原记录不被就地修改
    assert rebuilt["nodes"][0] is GRAPH["nodes"][0]
    assert rebuilt["nodes"][1] is not GRAPH["nodes"][1]
    assert GRAPH["nodes"][1]["args"]["url"] == "http://host:0/v1/"


def test_with_refreshed_service_urls_only_touches_moved_nodes():
    graph = {"nodes": [{"id": "a", "args": {"url": "http://old/v1/", "type": "local"}},
                       {"id": "b", "args": {"url": "http://old/v1/"}}],
             "edges": [], "resources": []}
    rebuilt = EngineExecutor._with_refreshed_service_urls(graph, {"b": "http://new/v1/"})
    assert rebuilt["nodes"][0] is graph["nodes"][0]
    assert rebuilt["nodes"][1] == {"id": "b", "args": {"url": "http://new/v1/"}}
    assert graph["nodes"][1]["args"]["url"] == "http://old/v1/"


def test_no_rebuild_when_endpoint_unchanged(monkeypatch):
    _start_engine(monkeypatch, _executor(monkeypatch), "http://host:1/v1/")
    later_request = _executor(monkeypatch)
    _resolve_to(monkeypatch, "http://host:1/v1/")
    later_request._rebuild_if_service_moved()
    assert later_request.started == []


def test_no_rebuild_when_unresolvable_or_stopped(monkeypatch):
    # 解析不到(AMS 抖动): 保持现状, 不能因此重建
    _start_engine(monkeypatch, _executor(monkeypatch), "http://host:1/v1/")
    later_request = _executor(monkeypatch)
    _resolve_to(monkeypatch, None)
    later_request._rebuild_if_service_moved()
    assert later_request.started == []

    # 引擎已被停掉: 清掉过期记录即可
    _resolve_to(monkeypatch, "http://host:2/v1/")
    later_request.running = False
    later_request._rebuild_if_service_moved()
    assert later_request.started == []
    assert "draft-app" not in engine_executor._ENGINE_SERVICE_SNAPSHOTS


def test_graph_without_infer_service_never_rebuilds(monkeypatch):
    graph = {"nodes": [{"id": "start"}, {"id": "llm"}], "edges": [], "resources": []}
    executor = _executor(monkeypatch)
    _resolve_to(monkeypatch, "http://host:1/v1/")
    executor._engine, executor.running = type("_E", (), {"start": staticmethod(lambda **kw: None)})(), False
    monkeypatch.setattr(executor, "_setup_database_connection", lambda: None)
    EngineExecutor.start_engine(executor, graph)
    assert engine_executor._ENGINE_SERVICE_SNAPSHOTS["draft-app"]["service_urls"] == {}
    executor.running = True
    executor._rebuild_if_service_moved()  # 没有推理服务节点: 无事可做
    assert executor.started == []


def test_stop_engine_forgets_record(monkeypatch):
    executor = _executor(monkeypatch)
    _start_engine(monkeypatch, executor, "http://host:1/v1/")
    executor.running = True
    executor._engine.release_node = lambda engine_id: executor.released.append(engine_id)
    executor.stop_engine()
    assert executor.released == ["draft-app"]
    assert "draft-app" not in engine_executor._ENGINE_SERVICE_SNAPSHOTS
