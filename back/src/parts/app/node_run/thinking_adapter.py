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

"""前端思考开关(enable_think 三态)到各模型族实际请求参数的统一映射。

映射矩阵依据 docs/openai-format-and-thinking-control-plan.md B3 节:
- Qwen3 系列: vLLM 用 chat_template_kwargs.enable_thinking; DashScope 用顶层 enable_thinking
- DeepSeek-V3.1/V3.2: vLLM 用 chat_template_kwargs.thinking; DeepSeek API 用顶层 thinking.type
- DeepSeek-R1 系 / QwQ: 思考不可关(always), 不传参数
- 其他模型: 不思考(none), 不传参数
"""

from parts.models_hub.model_list import get_model_thinking_meta

THINK_DEFAULT = "default"
THINK_ON = "on"
THINK_OFF = "off"


def build_local_thinking_kwargs(enable_think, model_name):
    """本地推理服务(vLLM OpenAI server)的思考参数, 并入 hyperparameter 透传。"""
    meta = get_model_thinking_meta(model_name)
    if enable_think not in (THINK_ON, THINK_OFF) or meta["type"] != "toggle":
        return {}
    return {"chat_template_kwargs": {meta["kwarg"]: enable_think == THINK_ON}}


def build_online_thinking_kwargs(enable_think, model_name):
    """在线模型请求的顶层思考参数, 并入 static_params。

    仅 Qwen3(DashScope)与 DeepSeek-V3.1/V3.2 需要传, 其余返回 {}。
    """
    meta = get_model_thinking_meta(model_name)
    if enable_think not in (THINK_ON, THINK_OFF) or meta["type"] != "toggle":
        return {}
    kwarg = meta.get("kwarg")
    if kwarg == "enable_thinking":
        return {"enable_thinking": enable_think == THINK_ON}
    if kwarg == "thinking":
        return {"thinking": {"type": "enabled" if enable_think == THINK_ON else "disabled"}}
    return {}
