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

import copy
import json
import logging
import threading
import time
import uuid
from collections.abc import Generator
from typing import Any, Optional, Union

from flask_login import current_user

import lazyllm
from lazyllm.engine import LightEngine

from configs import lazy_config
from libs.filetools import FileTools
from parts.db_manage.service import DBManageService
from parts.tools.model import ToolAuth

from .lazy_converter import LazyConverter
from .node_infer import INFER_SERVICE_KEY, resolve_infer_service_url


# 进程级: engine_id -> {"graph_data": 启动引擎用的图, "service_urls": 构建时各推理服务节点的地址}
#
# EngineExecutor 是每次请求新建的短生命周期对象, 而引擎(LightEngine)是进程级单例。
# 「这台引擎构建时各推理服务解析到的地址」必须跨请求保存, 后续运行才能发现服务重启导致的端口漂移。
_ENGINE_SERVICE_SNAPSHOTS = {}
_ENGINE_SERVICE_LOCK = threading.Lock()


class EngineExecutor:
    """引擎执行器。

    负责底层引擎执行和数据处理。
    """

    def __init__(
        self, engine_id: str = None, node_id: str = None, report_url: str = None
    ):
        """初始化引擎执行器。

        Args:
            engine_id (str, optional): 引擎ID
            node_id (str, optional): 节点ID
            report_url (str, optional): 报告URL

        Returns:
            None: 无返回值

        Raises:
            Exception: 当初始化失败时抛出
        """
        self._engine_id = engine_id or str(uuid.uuid4())
        self._engine = LightEngine()
        self._logger = logging.getLogger(f"EngineExecutor.{self._engine_id}")
        self._engine.set_report_url(report_url)
        self._node_id = node_id

    # ==================== Internal Methods ====================

    def _validate_graph_data(self, graph_data: dict[str, Any]) -> None:
        """验证图数据完整性。

        Args:
            graph_data (dict): 图数据

        Returns:
            None: 无返回值

        Raises:
            ValueError: 当图数据格式不正确时抛出
        """
        if not isinstance(graph_data, dict):
            raise ValueError("Graph data must be a dictionary")

        required_keys = ["nodes", "edges", "resources"]
        for key in required_keys:
            if key not in graph_data:
                graph_data[key] = []

        if not graph_data["nodes"]:
            raise ValueError(
                "图数据验证失败：图数据必须包含至少一个节点。"
                "可能的原因：1) 节点不存在或已被删除；2) 节点构建失败；3) 工作流数据异常。"
                "建议：请刷新页面以同步最新数据，或检查节点配置是否正确。"
            )

    def _setup_database_connection(self) -> None:
        """设置数据库连接信息。

        Returns:
            None: 无返回值

        Raises:
            Exception: 当设置失败时抛出
        """
        try:
            db_service = DBManageService(current_user)
            db_connect_config = lazy_config.SQLALCHEMY_DATABASE_DICT.copy()

            tool_auth_table_info = {
                "name": "tool_auth",
                "comment": "Tool authentication table",
                "columns": db_service.get_model_columns_info(ToolAuth),
            }
            db_connect_config["tables_info_dict"] = {"tables": [tool_auth_table_info]}

            self._engine.set_db_connect_message(db_connect_config)

        except Exception as e:
            self._logger.warning(f"Database connection setup failed: {e}")

    def _parse_input_files(
        self, inputs, files: list
    ) -> tuple[list[str], dict[str, str]]:
        """解析输入文件参数。

        Args:
            inputs: 输入数据
            files (list): 文件列表

        Returns:
            tuple: 包含lazyllm文件和上传文件的元组

        Raises:
            Exception: 当解析失败时抛出
        """

        lazyllm_files = []
        upload_files = []
        if files and len(files) > 0:
            is_preview = False
            for item in files:
                if isinstance(item, int):
                    tempFile = inputs[item]
                    if isinstance(tempFile, dict) and tempFile.get("value"):
                        upload_files.append(tempFile["value"])

                elif isinstance(item, dict) and item.get("value"):
                    if item.get("id") and item["id"] == "START_DEFAULT_FILE":
                        lazyllm_files.append(item["value"])
                        is_preview = True

            if not is_preview:
                inputs_copy = copy.deepcopy(inputs)
                inputs.clear()
                new_item = lazyllm.formatter.file(formatter="encode")(
                    {
                        "query": inputs_copy[0] if inputs_copy else "",
                        "files": upload_files,
                    }
                )
                inputs.append(new_item)

        return lazyllm_files

    def _process_task_outputs(self, task_outputs: Any) -> Any:
        """处理任务输出结果。

        Args:
            task_outputs (Any): 任务输出结果

        Returns:
            Any: 处理后的输出结果

        Raises:
            Exception: 当处理失败时抛出
        """
        if isinstance(task_outputs, str):
            return self._parse_media_content(task_outputs)
        elif isinstance(task_outputs, (list, tuple, lazyllm.package)):
            original_type = type(task_outputs)
            processed_outputs = list(task_outputs)
            for index in range(len(processed_outputs)):
                if isinstance(processed_outputs[index], str):
                    processed_outputs[index] = self._parse_media_content(
                        processed_outputs[index]
                    )
            return original_type(processed_outputs)

        # Ensure return list format
        if not isinstance(task_outputs, lazyllm.package):
            return [task_outputs]

        return task_outputs

    def _parse_media_content(self, content: str) -> Union[str, dict[str, Any]]:
        """解析媒体文件内容。

        Args:
            content (str): 媒体文件内容

        Returns:
            Union[str, dict]: 解析后的内容或原始内容

        Raises:
            Exception: 当解析失败时抛出
        """
        if not isinstance(content, str):
            return content

        media_mark_prefix = "<lazyllm-query>"
        left_brace_index = content.find(media_mark_prefix + "{")
        if left_brace_index < 0:
            return content

        try:
            right_brace_index = content.index("}", left_brace_index + 1)
            json_string = content[left_brace_index : right_brace_index + 1][
                len(media_mark_prefix) :
            ]
            media_data = json.loads(json_string)
            media_data["__mark__"] = media_mark_prefix
            media_data["raw"] = (
                content[:left_brace_index] + content[right_brace_index + 1 :]
            )
            media_data["file_urls"] = [
                FileTools.parse_lazyllm_path_to_url(file_path)
                for file_path in media_data["files"]
            ]
            return media_data
        except Exception as e:
            self._logger.exception(f"Media file parsing failed: {e}")
            return content

    # ==================== Public Methods ====================

    @property
    def engine_id(self) -> str:
        """Get engine global ID"""
        return self._engine_id

    def process_workflow(self, workflow) -> dict[str, Any]:
        """Process workflow data

        Args:
            workflow: Workflow object

        Returns:
            Converted graph data
        """
        try:
            if self._node_id:
                graph_data = LazyConverter.convert_workflow_single_node_to_lazy(
                    workflow, self._node_id, app_id=self._engine_id
                )
            else:
                graph_data = LazyConverter.convert_workflow_to_lazy(
                    workflow, app_id=self._engine_id
                )

            check_res = LazyConverter.is_graph_can_run(graph_data)
            if not check_res:
                raise ValueError(
                    "图数据处理失败：存在构建失败的节点。"
                    "建议：请检查节点配置是否正确，或刷新页面后重试。"
                )

            self._validate_graph_data(graph_data)
            self._logger.info(
                f"Graph data processing completed: nodes={len(graph_data.get('nodes', []))}, "
                f"edges={len(graph_data.get('edges', []))}"
            )

            return graph_data
        except ValueError as e:
            # ValueError 已经包含友好的中文错误信息，直接抛出
            self._logger.error(f"图数据处理失败: {e}")
            raise
        except Exception as e:
            self._logger.error(f"图数据处理失败: {e}", exc_info=True)
            raise ValueError(
                f"图数据处理失败: {str(e)}。"
                "建议：请检查工作流配置是否正确，或刷新页面后重试。"
            )

    def add_server_resource_if_needed(
        self, resources: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Add server resource if not exists"""
        has_server = any(resource.get("kind") == "server" for resource in resources)
        if not has_server:
            server_id = str(uuid.uuid4())
            server_resource = {
                "id": server_id,
                "kind": "server",
                "name": server_id,
                "args": {},
            }
            resources.append(server_resource)
        return resources

    def start_engine(self, graph_data: dict[str, Any]) -> str:
        """Start LightEngine

        Args:
            graph_data: Graph data

        Returns:
            Engine global ID

        Raises:
            ValueError: Raised when startup fails
        """
        try:
            # Stop existing instance first
            self.stop_engine()

            # Configure database connection
            self._setup_database_connection()

            # Extract graph data components
            nodes = graph_data.get("nodes", [])
            edges = graph_data.get("edges", [])
            resources = graph_data.get("resources", [])
            history_ids = LazyConverter.find_history_list(graph_data) or []

            # Start engine
            self._logger.info(
                f"Starting LightEngine: gid={self._engine_id}, "
                f"nodes={len(nodes)}, edges={len(edges)}, resources={len(resources)}"
            )

            self._evict_cached_infer_nodes(nodes)
            self._engine.start(
                nodes=nodes,
                edges=edges,
                resources=resources,
                gid=self._engine_id,
                _history_ids=history_ids,
            )
            _ENGINE_SERVICE_SNAPSHOTS[self._engine_id] = {
                "graph_data": graph_data,
                "service_urls": self._collect_service_urls(nodes),
            }

            self._logger.info(f"LightEngine started successfully: {self._engine_id}")
            return self._engine_id
        except Exception as e:
            _ENGINE_SERVICE_SNAPSHOTS.pop(self._engine_id, None)
            self._logger.error(f"LightEngine startup failed: {e}",stack_info=True)
            raise ValueError(f"运行失败，请检查画布配置是否正确")

    def _evict_cached_infer_nodes(self, nodes):
        """把进程级缓存里的同名推理服务节点清掉, 让本次启动按当前地址重建。

        LightEngine 按节点 id 缓存已构建的节点, 同一应用的已发布引擎和草稿引擎节点 id 相同。
        不清的话会直接复用别的引擎留下的模块, 带着那台引擎构建那一刻的(可能已失效的)服务地址:
        服务重启后第一次「启用调试」就会连到旧端口。
        """
        cached = getattr(self._engine, "_nodes", None)
        if cached is None:
            return
        for node in nodes:
            if isinstance(node, dict) and node.get(INFER_SERVICE_KEY):
                cached.pop(node.get("id"), None)

    @staticmethod
    def _collect_service_urls(nodes):
        """图里每个推理服务节点此刻解析到的服务地址(解析不到的不计入)。"""
        urls = {}
        for node in nodes:
            identity = node.get(INFER_SERVICE_KEY) if isinstance(node, dict) else None
            if not identity:
                continue
            try:
                url = resolve_infer_service_url(identity)
            except Exception as e:  # 解析失败按未知处理, 不触发重建
                logging.getLogger(f"EngineExecutor").warning(
                    f"resolve infer service url failed: {e}"
                )
                url = None
            if url:
                urls[node.get("id")] = url
        return urls

    def _moved_service_urls(self, record):
        """构建之后地址变了的推理服务节点 {node_id: 新地址}; 没变化或解析不到时为空。"""
        current = self._collect_service_urls(record["graph_data"].get("nodes", []))
        built = record["service_urls"]
        return {
            node_id: url
            for node_id, url in current.items()
            if built.get(node_id) not in (None, url)
        }

    def _rebuild_if_service_moved(self):
        """推理服务重启后 vLLM 端口会变, 引擎里的模块用的却是构建那一刻的地址。

        每次运行前重新解析一遍, 地址变了就重建引擎: 已发布应用、调试中的画布在服务重启后
        无需重新发布 / 重新启用调试即可恢复。解析不到(AMS 不可达等)时不做任何事。
        """
        record = _ENGINE_SERVICE_SNAPSHOTS.get(self._engine_id)
        if not record or not record["service_urls"]:
            return
        if not self.is_engine_running():
            _ENGINE_SERVICE_SNAPSHOTS.pop(self._engine_id, None)
            return
        if not self._moved_service_urls(record):
            return
        # 绝大多数运行走不到这里(地址没变直接返回), 不拿锁; 拿到锁后要重新比对,
        # 并发的另一个请求可能已经重建过
        with _ENGINE_SERVICE_LOCK:
            record = _ENGINE_SERVICE_SNAPSHOTS.get(self._engine_id)
            if not record:
                return
            moved = self._moved_service_urls(record)
            if not moved:
                return
            self._logger.info(
                f"Inference service endpoint changed for nodes {sorted(moved)}; "
                f"rebuilding engine {self._engine_id}"
            )
            self.start_engine(self._with_refreshed_service_urls(record["graph_data"], moved))

    @staticmethod
    def _with_refreshed_service_urls(graph_data, moved):
        """把图里推理服务节点的地址换成新解析到的。

        引擎拿到的是转换好的图, 节点 args.url 是转换那一刻写死的; 原样重建还是旧地址。
        只改地址这一项, 其余沿用原节点(画布若被编辑过, 会走正常的重新启用调试)。
        """
        nodes = []
        for node in graph_data.get("nodes", []):
            if isinstance(node, dict) and node.get("id") in moved:
                node = {**node, "args": {**(node.get("args") or {}), "url": moved[node["id"]]}}
            nodes.append(node)
        return {**graph_data, "nodes": nodes}

    def stop_engine(self) -> None:
        """Stop LightEngine"""
        try:
            if self.is_engine_running():
                self._logger.info(f"Stopping LightEngine: {self._engine_id}")
                self._engine.release_node(self._engine_id)
            _ENGINE_SERVICE_SNAPSHOTS.pop(self._engine_id, None)
        except Exception as e:
            self._logger.exception(f"Error occurred while stopping LightEngine: {e}")

    def is_engine_running(self) -> bool:
        """Check if engine is running"""
        try:
            graph_node = self._engine.build_node(self._engine_id)
            return graph_node is not None
        except Exception:
            return False

    def get_engine_urls(self) -> tuple[str, str]:
        """Get engine URL information"""
        web_url = api_url = ""

        try:
            graph_node = self._engine.build_node(self._engine_id).func
            web_url = getattr(graph_node, "_web", {}).get("url", "") or ""
        except Exception:
            pass

        try:
            graph_node = self._engine.build_node(self._engine_id).func
            api_url = getattr(graph_node, "api_url", "") or ""
        except Exception:
            pass

        return web_url, api_url

    def execute_sync_task(
        self,
        inputs: list,
        input_files: Optional[list] = None,
        chat_history: Optional[list] = None,
        session_id: Optional[str] = None,
    ) -> Any:
        """Execute synchronous task

        Args:
            inputs: Input list
            input_files: File list
            chat_history: Chat history
            session_id: Session ID

        Returns:
            Task execution results
        """
        self._logger.info(f"Starting sync execution: inputs={inputs}")
        try:
            self._rebuild_if_service_moved()
            lazyllm.globals._init_sid(session_id or str(uuid.uuid4()))
            self._clear_think_queue()

            # Parse file parameters
            lazyllm_files = self._parse_input_files(inputs, input_files or [])

            # Execute task
            task_outputs = self._engine.run(
                self._engine_id,
                *inputs,
                _lazyllm_history=chat_history,
                _lazyllm_files=lazyllm_files,
                _file_resources={},
            )

            # Process outputs
            processed_outputs = self._process_task_outputs(task_outputs)

            self._logger.info("Sync execution completed")
            return processed_outputs

        except Exception as e:
            self._logger.error(f"Sync execution failed: {e}")
            raise

    @staticmethod
    def _clear_think_queue():
        """清空当前会话的 think 队列。

        LightEngine.run 只清默认队列; 思考内容(cls='think')走的是独立的 think 队列,
        上一轮被中断的流式、或非流式跑流式节点留下的思考片段会一直残留, 同一会话 ID
        的下一轮流式输出会把它们当成新内容下发。
        """
        lazyllm.FileSystemQueue.get_instance("think").clear()

    def execute_stream_task(
        self,
        inputs: list,
        input_files: Optional[list] = None,
        chat_history: Optional[list] = None,
        session_id: Optional[str] = None,
    ) -> Generator[str, None, None]:
        """Execute streaming task

        Args:
            inputs: Input list
            input_files: File list
            chat_history: Chat history
            session_id: Session ID

        Yields:
            Streaming output results
        """
        self._logger.info(f"Starting stream execution: inputs={inputs}")

        try:
            self._rebuild_if_service_moved()
            lazyllm.globals._init_sid(session_id or str(uuid.uuid4()))
            self._clear_think_queue()

            lazyllm_files = self._parse_input_files(inputs, input_files or [])

            with lazyllm.ThreadPoolExecutor(1) as executor:
                future = executor.submit(
                    self._engine.run,
                    self._engine_id,
                    *inputs,
                    _lazyllm_history=chat_history,
                    _lazyllm_files=lazyllm_files,
                    _file_resources={},
                )

                # Process streaming output
                # 思考内容走独立的 think 队列(cls='think'), 原实现只读默认队列导致
                # reasoning_content 被静默丢弃。这里双队列消费, 思考段以内联
                # <think>...</think> 标记混入文本流, 前端做状态机解析与折叠展示。
                stream_result = ""
                think_queue = lazyllm.FileSystemQueue.get_instance("think")
                in_think = False
                while True:
                    think_value = think_queue._dequeue(think_queue.sid)
                    default_value = lazyllm.FileSystemQueue()._dequeue(
                        lazyllm.FileSystemQueue().sid
                    )
                    if think_value:
                        part_result = "".join(think_value)
                        stream_result += part_result
                        if not in_think:
                            in_think = True
                            yield "<think>"
                        yield part_result
                    if default_value:
                        part_result = "".join(default_value)
                        stream_result += part_result
                        if in_think:
                            in_think = False
                            yield "</think>"
                        yield part_result
                    if not default_value and not think_value:
                        if future.done():
                            break
                        # 两队列为空时让出 CPU: 这一轮本来就查不到数据, 空转只会白耗
                        # 每轮两次队列读
                        time.sleep(0.01)
                if in_think:
                    yield "</think>"

                # Get final result
                final_result = future.result()
                final_result = self._process_task_outputs(final_result)
                return final_result

        except Exception as e:
            self._logger.error(f"Stream execution failed: {e}")
            raise

    def process_single_node_graph(self, workflow, node_id) -> dict[str, Any]:
        try:
            converter = LazyConverter(workflow)
        except Exception as e:
            self._logger.error(f"工作流数据转换失败: {e}")
            raise ValueError(
                f"工作流数据异常，无法处理。错误详情: {str(e)}。"
                "建议：请刷新页面以同步最新数据。"
            )
        
        try:
            graph_data = converter.single_virtual_node_graph(node_id)
        except KeyError as e:
            self._logger.error(f"节点 {node_id} 不存在: {e}")
            raise ValueError(
                f"节点不存在或已被删除。"
                "建议：请刷新页面以同步最新数据，或检查节点是否已被删除。"
            )
        except ValueError as e:
            # single_virtual_node_graph 已经提供了友好的错误信息，直接抛出
            self._logger.error(f"节点 {node_id} 图数据生成失败: {e}")
            raise
        except Exception as e:
            self._logger.error(f"节点 {node_id} 处理失败: {e}", exc_info=True)
            raise ValueError(
                f"节点处理失败: {str(e)}。"
                "建议：请检查节点配置是否正确，或刷新页面后重试。"
            )
        
        check_res = LazyConverter.is_graph_can_run(graph_data)
        if not check_res:
            self._logger.error(
                f"节点 {node_id} 图数据验证失败: "
                f"nodes={len(graph_data.get('nodes', []))}, "
                f"edges={len(graph_data.get('edges', []))}, "
                f"resources={len(graph_data.get('resources', []))}"
            )
            raise ValueError(
                f"图数据验证失败：存在构建失败的节点。"
                "建议：请检查节点配置是否正确，或刷新页面后重试。"
            )

        self._validate_graph_data(graph_data)
        self._logger.info(
            f"节点 {node_id} 图数据处理完成: "
            f"nodes={len(graph_data.get('nodes', []))}, "
            f"edges={len(graph_data.get('edges', []))}"
        )

        return graph_data
