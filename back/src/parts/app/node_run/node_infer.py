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


import logging
import time

from .node_base import BaseNode, copy, parse_to_bool, track_new_attrs
from .thinking_adapter import build_local_thinking_kwargs, build_online_thinking_kwargs


# 运行时解析结果的进程内短缓存: 一次运行里同一个推理节点会被多次实例化
# (整图构建 / 单节点子图 / 校验 / 每次运行前的地址校验), 避免 AMS 被重复请求;
# AMS 故障时也只超时一次。
_URL_CACHE = {}  # service_id -> (过期时刻, url)
_URL_CACHE_TTL = 5.0

# 引擎节点描述里携带推理服务身份的键(与 extras-enable_backflow / extras-title 同级)
INFER_SERVICE_KEY = "extras-infer_service"


def infer_service_identity(data):
    """从节点数据里取出推理服务身份, 没有可用身份返回 None。

    画布节点持久化的 payload__url 只是选择服务时的快照: 服务重启后 vLLM
    随机端口漂移、由 legacy 切到 OpenAI 部署后路径形态变化, 都会让旧地址失效。
    可用的身份是 payload__service_id(服务表主键, 新节点写入), 或
    payload__service_name + payload__token(服务名 + 所属空间)。
    注意 payload__jobid 存的是 AMS endpoint 而不是任务号, 不能用来反查。
    """
    identity = {
        key: (data or {}).get(key)
        for key in ("payload__service_id", "payload__service_name", "payload__token")
    }
    if identity["payload__service_id"] or identity["payload__service_name"]:
        return identity
    return None


def find_infer_service(identity):
    """按服务身份查服务表, 查不到或无法判定时返回 None。"""
    from parts.inferservice.model import InferModelService

    if not identity:
        return None
    tenant_id = identity.get("payload__token")

    service_id = identity.get("payload__service_id")
    if service_id:
        try:
            service = InferModelService.query.get(int(service_id))
        except (TypeError, ValueError):
            service = None
        # 节点记了所属空间时必须一致, 避免串到别的空间的同名服务
        if service is not None and (not tenant_id or service.tenant_id == tenant_id):
            return service

    name = identity.get("payload__service_name")
    if not name:
        return None
    query = InferModelService.query.filter_by(name=name)
    if tenant_id:
        query = query.filter_by(tenant_id=tenant_id)
    rows = query.order_by(InferModelService.updated_time.desc()).all()
    # 没有空间信息且同名服务跨空间存在时无法判定是哪一个, 宁可不解析
    if tenant_id and rows:
        return rows[0]
    return rows[0] if len(rows) == 1 else None


def resolve_infer_service_url(identity):
    """按服务身份实时解析推理服务当前地址, 解析不到返回 None(调用方回退节点里的快照)。"""
    try:
        service = find_infer_service(identity)
    except Exception as e:
        # 查不到服务表(无应用上下文 / 数据库异常)时按解析不到处理, 不影响节点构建
        logging.warning(f"find infer service failed: {e}")
        return None
    if service is None:
        return None
    cached = _URL_CACHE.get(service.id)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    try:
        from parts.inferservice.service import InferService

        info = InferService().get_infer_model_service_by_id(service.id) or {}
        url = info.get("url") or None
    except Exception as e:
        logging.warning(f"resolve infer service url failed for service {service.id}: {e}")
        return None
    _URL_CACHE[service.id] = (time.monotonic() + _URL_CACHE_TTL, url)
    return url


class InferNode(BaseNode):
    """推理节点基类。

    提供在线模型和本地推理服务的统一接口。
    """

    def __init__(self, nodedata, context):
        """初始化推理节点。

        Args:
            nodedata (dict): 节点数据
            context: 运行上下文

        Returns:
            None: 无返回值

        Raises:
            Exception: 当初始化失败时抛出
        """
        super().__init__(nodedata, context)
        self._to_infer_data()

    @track_new_attrs
    def _to_infer_data(self):
        """转换为推理数据。

        Returns:
            None: 无返回值

        Raises:
            Exception: 当转换失败时抛出
        """
        model_source = self.get_data().get("payload__model_source", "online_model")
        if model_source == "online_model":
            self._to_online_infer_data()
        elif model_source == "inference_service":
            self._to_local_infer_data()

    def _to_local_infer_data(self):
        """转换为本地推理数据。

        Returns:
            None: 无返回值

        Raises:
            Exception: 当转换失败时抛出
        """
        self.base_model = self.get_data().get("payload__base_model")
        self.deploy_method = self.get_data().get("payload__deploy_method", "auto")
        self.url = self._resolve_infer_service_url() or self.get_data().get(
            "payload__url", False
        )
        self.type = "local"

        if "暂无数据" in [self.base_model, self.deploy_method, self.url]:
            self.base_model = "internlm2_5-7b-chat"
            self.deploy_method = "Mindie"
            self.url = "https://maas.sensecore.dev/generate"

    _URL_CACHE = _URL_CACHE  # 同一个字典对象, 便于按类名清缓存

    def _infer_service_identity(self):
        """节点里记录的推理服务身份(运行时重新解析地址用); 没有可用身份返回 None。"""
        return infer_service_identity(self.get_data())

    def _resolve_infer_service_url(self):
        """运行时按服务身份重新解析推理服务 URL, 解析不到返回 None(调用方回退 payload__url)。"""
        return resolve_infer_service_url(self._infer_service_identity())

    def _find_infer_service(self):
        """按节点里记录的服务身份查服务表, 查不到或无法判定时返回 None。"""
        return find_infer_service(self._infer_service_identity())

    def _to_online_infer_data(self):
        """转换为在线推理数据。

        Returns:
            None: 无返回值

        Raises:
            ValueError: 当API key 和 proxy_url 同时缺失时抛出
        """
        if len((self.get_data().get("payload__base_url", "")).strip()) > 0:
            self.base_url = (self.get_data().get("payload__base_url", "")).strip()

        self.base_model = self.get_data().get("payload__base_model")
        self.source = self.get_data().get("payload__source")
        try:
            key_dict = self.get_model_apikey_by_id(
                self.get_data().get("payload__model_id")
            )
        except Exception as e:
            # 如果出现异常，尝试使用模型名称查找模型
            key_dict = self.get_model_apikey_by_name(self.base_model)

        if not key_dict:
            # 如果没有通过ID找到模型，尝试使用模型名称查找模型
            key_dict = self.get_model_apikey_by_name(self.base_model)

        api_key = key_dict.get("api_key", "")
        secret_key = key_dict.get("secret_key", "")
        proxy_url = key_dict.get("proxy_url", "")
        if api_key or proxy_url:
            self.api_key = api_key
            if proxy_url:
                # 画布中的base_url优先级更高
                base_url = (self.get_data().get("payload__base_url", "")).strip()
                self.base_url = base_url if base_url else proxy_url
        else:
            raise ValueError("API key is required for online inference.")
        if secret_key:
            self.api_key = f"{api_key}:{secret_key}"
        self.type = "online"

    @classmethod
    def is_infer_node(cls, node_type: dict):
        """检查是否为推理节点。

        Args:
            node_type (dict): 节点类型数据

        Returns:
            bool: 是否为推理节点

        Raises:
            Exception: 当检查失败时抛出
        """
        source = node_type.get("payload__model_source", "")
        return source == "online_model" or source == "inference_service"


class LLMNode(InferNode):
    use_history: bool
    prompt: str
    stream: bool
    source: str
    base_model: str
    token: str = None
    jobid: str
    input_keys: list
    base_url: str
    buildin_history: list
    output_format_split: str = "||output_format_split||"

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.use_history = parse_to_bool(self.get_data().get("payload__use_history"))
        self.prompt = copy.deepcopy(self.get_data().get("payload__prompt"))
        self.buildin_history = self.get_data().get("payload__example_dialogs", [])
        self.stream = parse_to_bool(self.get_data().get("payload__stream"))

        generate_control = self.get_data().get("payload__model_generate_control", {})
        self.temperature = generate_control.get("payload__temperature", 0.8)
        self.top_p = generate_control.get("payload__top_p", 0.7)
        self.max_tokens = generate_control.get("payload__max_tokens", 4096)
        self.enable_think = generate_control.get("payload__enable_think", "default")
        self.hyperparameter = {
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_tokens": self.max_tokens,
        }
        if self.get_data().get("payload__model_source") == "inference_service":
            self.hyperparameter.update(
                build_local_thinking_kwargs(self.enable_think, self.base_model)
            )
        input_shape = self.get_data().get("config__input_shape") or []
        self.input_keys = [data.get("variable_name") for data in input_shape]

        self.jobid = self.get_data().get("payload__jobid")
        # if self.jobid:
        #     self.token = self.get_data().get("payload__token")
        self.model_source = self.get_data().get("payload__source")

    def get_type(self):
        return "LLM"

    def _construct_output_example(self, output_shape):
        output_example = {}
        for item in output_shape:
            if item["variable_type"] == "dict":
                output_example[item["variable_name"]] = self._construct_output_example(
                    item["variable_type_detail"]
                )
            else:
                output_example[item["variable_name"]] = (
                    f"""type: {item['variable_type']}, description: {item['variable_description']}"""
                )
        return output_example

    def _to_dict(self, result):
        result = super()._to_dict(result)

        result["extras-use_history"] = self.use_history
        result["args"].update(
            {
                "keys": self.input_keys,
                "prompt": self.prompt,
                "stream": self.stream,
            }
        )

        if self.get_data().get("payload__model_source", "") == "inference_service":
            # 引擎执行器据此在每次运行前校验服务地址、地址漂移时重建节点
            identity = self._infer_service_identity()
            if identity:
                result[INFER_SERVICE_KEY] = identity

        if self.get_data().get("payload__model_source", "") == "online_model":
            result["args"]["static_params"] = {
                "temperature": self.temperature,
                "top_p": self.top_p,
            }

            if self.get_data().get("payload__deploy_method", "") in [
                "LMDeploy",
                "Lightllm",
            ]:
                result["args"]["static_params"]["max_new_tokens"] = self.max_tokens
            else:
                result["args"]["static_params"]["max_tokens"] = self.max_tokens

            result["args"]["static_params"].update(
                build_online_thinking_kwargs(self.enable_think, self.base_model)
            )

        assert (
            isinstance(self.buildin_history, list)
            and len(self.buildin_history) % 2 == 0
        ), "buildin_history must be a list of lists, each containing a user message and an assistant message"
        if len(self.buildin_history) > 0:
            result["args"]["history"] = self.buildin_history

        if self.token:
            result["args"]["token"] = self.token

        return result


class EmbeddingResource(InferNode):
    """嵌入资源节点。

    用于处理文本嵌入相关的推理任务。
    """

    def __init__(self, nodedata, context):
        """初始化嵌入资源节点。

        Args:
            nodedata (dict): 节点数据
            context: 运行上下文

        Returns:
            None: 无返回值

        Raises:
            Exception: 当初始化失败时抛出
        """
        super().__init__(nodedata, context)

    def get_type(self):
        """获取节点类型。

        Returns:
            str: 节点类型标识

        Raises:
            Exception: 当获取失败时抛出
        """
        return "Embedding"


class RerankerResource(InferNode):
    """重排序资源节点。

    用于处理文本重排序相关的推理任务。
    """

    def __init__(self, nodedata, context):
        """初始化重排序资源节点。

        Args:
            nodedata (dict): 节点数据
            context: 运行上下文

        Returns:
            None: 无返回值

        Raises:
            Exception: 当初始化失败时抛出
        """
        super().__init__(nodedata, context)

    def get_type(self):
        """获取节点类型。

        Returns:
            str: 节点类型标识

        Raises:
            Exception: 当获取失败时抛出
        """
        return "OnlineEmbedding"

    def _to_dict(self, result):
        """转换为字典格式。

        Args:
            result (dict): 基础结果字典

        Returns:
            dict: 转换后的字典

        Raises:
            Exception: 当转换失败时抛出
        """
        result = super()._to_dict(result)
        result["args"] = {
            "source": self.source,
            "embed_type": "rerank",
            "base_model": self.base_model,
            "api_key": self.api_key,
        }
        if hasattr(self, "base_url"):
            result["args"].update({"base_url": self.base_url})
        return result


class LLMResource(InferNode):
    """LLM资源节点。

    用于处理大语言模型相关的推理任务。
    """

    def __init__(self, nodedata, context):
        """初始化LLM资源节点。

        Args:
            nodedata (dict): 节点数据
            context: 运行上下文

        Returns:
            None: 无返回值

        Raises:
            Exception: 当初始化失败时抛出
        """
        super().__init__(nodedata, context)

    def get_type(self):
        """获取节点类型。

        Returns:
            str: 节点类型标识

        Raises:
            Exception: 当获取失败时抛出
        """
        return "LLM"

    def _to_dict(self, result):
        """转换为字典格式。

        Args:
            result (dict): 基础结果字典

        Returns:
            dict: 转换后的字典

        Raises:
            Exception: 当转换失败时抛出
        """
        result = super()._to_dict(result)
        return result


class SimpleNodeWithLLM(BaseNode):
    """简单LLM节点。

    提供LLM功能的简单节点实现。
    """

    def __init__(self, nodedata, context):
        """初始化简单LLM节点。

        Args:
            nodedata (dict): 节点数据
            context: 运行上下文

        Returns:
            None: 无返回值

        Raises:
            Exception: 当初始化失败时抛出
        """
        super().__init__(nodedata, context)
        self._prepare_llm_resource()

    def _prepare_llm_resource(self):
        """准备LLM资源。

        Returns:
            None: 无返回值

        Raises:
            Exception: 当准备失败时抛出
        """
        temp_data = copy.deepcopy(self.nodedata)

        import uuid

        self.model_id = str(uuid.uuid4())
        temp_data.update({"id": self.model_id})

        self.run_context.id_map_basenode[self.model_id] = LLMNode(
            temp_data, self.run_context
        )
        self.set_used_resources("llm", self.model_id)


class RerankerNode(BaseNode):
    type: str
    target: str
    output_format: str
    join: bool
    arguments: dict

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.type = self.get_data().get("payload__type")
        self.target = self.get_data().get("payload__target")
        self.output_format = self.get_data().get("payload__output_format")
        self.join = parse_to_bool(self.get_data().get("payload__join"))
        self.arguments = self.get_data().get("payload__arguments")
        self._deal_arguments_data(nodedata)

    def _deal_arguments_data(self, nodedata):
        model_source = self.arguments.get("model_source", "online_model")

        if (
            model_source == "online_model"
            and self.arguments
            and "model" in self.arguments
        ):
            self.arguments["model"] = RerankerResource(
                nodedata, self.run_context
            ).to_dict()
        elif (
            model_source == "inference_service"
            and self.arguments
            and "model" in self.arguments
        ):
            resource = RerankerResource(nodedata, self.run_context)
            self.arguments["model"] = self.get_data().get("payload__base_model")
            # 与其他推理节点一致: 优先用运行时解析到的服务地址, 解析不到再回退快照
            self.arguments["url"] = (
                getattr(resource, "url", None) or self.get_data().get("payload__url")
            )

        if self.type == "KeywordFilter":
            self.arguments["language"] = "zh"

    def _to_dict(self, result):
        result["args"] = {
            "type": self.type,
            "target": self.target or None,
            "output_format": (
                self.output_format if self.output_format != "node" else None
            ),
            "join": self.join,
            "arguments": self.arguments,
        }
        return result


class TTSNode(InferNode):
    """
    本地TTS模型, 文字转语音
    """

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)

    def _to_dict(self, result):
        result = super()._to_dict(result)
        result["args"]["target_dir"] = "/app/upload/tts"
        return result


class VQANode(InferNode):
    """
    图文理解
    """

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self._deal_args()

    @track_new_attrs
    def _deal_args(self):
        self.prompt = self.get_data().get("payload__prompt")
        file_resource_id = self.get_file_resource_id()  # use_resource
        if file_resource_id:
            self.file_resource_id = file_resource_id
            self.set_used_resources("file_resource_id", self.file_resource_id)


class STTNode(InferNode):
    """
    本地STT模型, 语音转文字
    """

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self._deal_args()

    @track_new_attrs
    def _deal_args(self):
        file_resource_id = self.get_file_resource_id()  # use_resource
        if file_resource_id:
            self.file_resource_id = file_resource_id
            self.set_used_resources("file_resource_id", self.file_resource_id)


class SDNode(InferNode):
    """
    本地SD模型, 图片生成
    """

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)

    def _to_dict(self, result):
        result = super()._to_dict(result)
        result["args"]["target_dir"] = "/app/upload/sd"
        return result


class ParameterExtractorNode(SimpleNodeWithLLM):
    params: list  # 参数说明：[{"name": "year", "type": "int", "description": "年份","require"：true}]

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.params = self.get_data().get("payload__params", [])

    def _to_dict(self, result):
        result = super()._to_dict(result)

        # 初始化四个空列表
        param: list[str] = []
        param_type: list[str] = []  # 使用 type_ 避免与内置关键字 type 冲突
        description: list[str] = []
        require: list[bool] = []

        # 遍历 params 列表，填充各个列表
        for item in self.params:
            param.append(item.get("name"))
            param_type.append(item.get("type"))
            description.append(item.get("description", ""))
            require.append(item.get("require", False))
        result["args"] = {
            "base_model": self.model_id,
            "param": param,
            "type": param_type,
            "description": description,
            "require": require,
        }
        return result

    def get_type(self):
        return "ParameterExtractor"


class QustionRewriteNode(SimpleNodeWithLLM):
    base_model: str
    out_type: str  # 参数说明：大模型输出要求，返回str、list
    rewrite_prompt: str  # 重写问题的提示词

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.rewrite_prompt = self.get_data().get("payload__prompt")
        self.out_type = (
            self.get_data().get("config__output_shape")[0].get("variable_type", None)
            if self.get_data().get("config__output_shape")
            else None
        )

    def _to_dict(self, result):
        result = super()._to_dict(result)

        result["args"] = {
            "base_model": self.model_id,
            "rewrite_prompt": self.rewrite_prompt,
            "formatter": self.out_type,
        }
        return result


class IntentionNode(SimpleNodeWithLLM):
    prompt: str
    constrain: str
    attention: str
    nodes: dict[str, list[BaseNode]]

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.prompt = self.get_data().get("payload__prompt")
        self.constrain = self.get_data().get("payload__constrain")
        self.attention = self.get_data().get("payload__attention")
        self.nodes: dict[str, list[BaseNode]] = {}
        self.fork_map_casedict = {}

    def get_children(self):
        return [child for child_list in self.nodes.values() for child in child_list]

    def _to_dict(self, result):
        result = super()._to_dict(result)
        default = self.nodes.pop("default", [])
        self.nodes.update({"default": default})

        result["args"] = {
            "base_model": self.model_id,
            "prompt": self.prompt if self.prompt else "",  # 提示词
            "constrain": self.constrain if self.constrain else "",  # 用户限制
            "attention": self.attention if self.attention else "",  # 注意事项
            "nodes": (
                {
                    key: [d for node in value if (d := node.to_dict())]
                    for key, value in self.nodes.items()
                }
                if self.nodes
                else {}
            ),  # 后续在处理时补充
        }

        return result

    def set_fork_map_casedict(self, casedata):
        self.fork_map_casedict[casedata["sourceHandle"]] = casedata


class FunctionCallNode(SimpleNodeWithLLM):
    base_model: str
    tools: list
    algorithm: str

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.tools = self.get_data().get("payload__tools", [])
        self.algorithm = self.get_data().get("payload__algorithm")
        self.set_used_resources("tools", self.tools)

    def _to_dict(self, result):
        result = super()._to_dict(result)
        result["args"] = {
            "base_model": self.model_id,  # use_resource
            "tools": self.tools,
            "algorithm": self.algorithm,
        }
        return result


class SqlCallNode(SimpleNodeWithLLM):
    base_model: str
    sql_manager: str
    sql_examples: list
    use_llm_for_sql_result: bool

    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)
        self.sql_manager = self.get_data().get("payload__sql_manager")
        self.sql_examples = self.get_data().get("payload__sql_examples")
        self.use_llm_for_sql_result = self.get_data().get(
            "payload__use_llm_for_sql_result"
        )
        self.set_used_resources("sql_manager", self.sql_manager)

    def _to_dict(self, result):
        result = super()._to_dict(result)
        result["args"] = {
            "base_model": self.model_id,  # use_resource
            "sql_manager": self.sql_manager,  # use_resource
            "sql_examples": self.sql_examples,
            "use_llm_for_sql_result": self.use_llm_for_sql_result,
        }
        return result


class OCRNode(InferNode):
    def __init__(self, nodedata, context):
        super().__init__(nodedata, context)

    def _to_dict(self, result):
        result = super()._to_dict(result)
        if "type" in result.get("args", {}):
            result["args"].pop("type")
        return result

    def get_type(self):
        return "OCR"
