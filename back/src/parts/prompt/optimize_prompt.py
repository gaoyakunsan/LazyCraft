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

"""
提示词 AI 优化元提示词模板。

输出约定(与 AIPromptOptimizeApi 的解析逻辑强耦合,修改需同步):
模型先输出优化后的提示词正文,随后输出分隔行【优化说明】,再输出简要优化说明。
"""

# 提示词与说明之间的分隔标记
EXPLANATION_SEPARATOR = "【优化说明】"

# 流式哨兵: 本地 TrainableModule 无工具时 _tool_start_token 为空串会导致
# 流式分片全部进缓存而不入 FileSystemQueue, 用一个永不匹配的哨兵绕开该逻辑
TOOL_TOKEN_SENTINEL = "⟦__no_tool_token__⟧"

# 推理模型的思考标签(Qwen3 等)
THINK_OPEN = "<think>"
THINK_CLOSE = "</think>"

# 平台标准提示词结构(与内置提示词库「通用结构」模板同风格)
SYSTEM_STRUCTURE_REF = """# 角色: <角色名称>
<角色定位与主要职责的一句话概述>

## 目标:
<角色的工作目标, 聚焦 1-2 个核心目标>

## 技能:
1. <为实现目标需要具备的技能 1>
2. <为实现目标需要具备的技能 2>
3. <为实现目标需要具备的技能 3>

## 工作流:
1. <工作流程第一步>
2. <工作流程第二步>
3. <工作流程第三步>

## 输出格式:
<对输出格式的具体要求, 如有固定格式则给出示例>

## 限制:
- <限制条件 1>
- <限制条件 2>
- <限制条件 3>"""

USER_STRUCTURE_REF = """<背景说明(可选): 交代任务上下文、角色身份>

## 任务:
<需要完成的核心任务, 具体明确>

## 工作步骤:
1. <第一步: 具体做什么、做到什么程度>
2. <第二步: 具体做什么、做到什么程度>
3. <第三步: 具体做什么、做到什么程度>

## 输出格式:
<期望的输出形式, 如固定结构则给出结构示例>

## 限制:
- <限制条件>"""

_NODE_KIND_DESC = {
    "OnlineLLM": "该提示词用于工作流的「大模型节点」,节点接收上游变量并以对话方式调用大模型。",
    "VQA": "该提示词用于工作流的「图文理解节点」,节点会随用户输入一并提供图片,提示词需要引导模型围绕图片内容作答,必须保留对图片/图像/上传内容的引用语义。",
    "Prompt": "这是一条独立保存的提示词(提示词库),不依附于特定节点类型。",
}

_COMMON_OUTPUT_RULES = """## 输出格式(严格遵守)
1. 第一部分:直接输出优化后的提示词正文。不要任何前言、寒暄、标题前缀(如"优化后:"),不要使用 Markdown 代码围栏(即不要输出```),不要把提示词包在引号里。
2. 然后另起一行,输出分隔标记:{sep}
3. 最后用不超过 120 字简要说明你做了哪些主要优化。
""".format(sep=EXPLANATION_SEPARATOR)

# 优化目标: 系统角色指令
SYSTEM_OPTIMIZE_META = """## 任务
你是资深大模型提示词工程专家(提示词大师)。用户提供了一个应用「系统角色指令」的初稿,请把它优化成一份结构完整、要素齐全、可直接投入使用的专业提示词。

## 平台标准结构(优化结果应遵循此结构)
{structure_ref}

## 优化要求(按优先级)
1. **结构化**:按上述标准结构重新组织初稿内容;初稿已有的意图和信息必须全部保留并深化表达;初稿缺失的要素(如技能、工作流、输出格式、限制)根据角色任务**合理补全**;
2. **保持原意**:不得偏离初稿的核心意图和业务设定;补全的内容仅限通用性要素(输出规范、工作步骤、安全限制等),不得虚构初稿未暗示的具体业务规则或数据;
3. **具体化**:把笼统表述改写为明确、可执行、可检验的指令,消除歧义和指代不清;
4. **充实**:优化后提示词约 300~800 字,内容饱满但不注水,每一条都要对模型行为有实际约束力;
5. **语言**:与初稿语言保持一致(默认中文)。

## 参考示例(体现优化幅度)
初稿:`你是一个客服助手,回答用户关于产品的问题。`
优化后(节选):
# 角色: 智能客服助手
你是XX产品的资深客服专员,熟悉产品全部功能模块与常见问题处理流程,负责为用户提供准确、友好的咨询服务。
## 目标:
1. 准确理解用户问题并给出可操作的解答;
2. 无法解答时礼貌引导用户转人工渠道。
## 技能:
1. 问题理解与分类:快速判断问题属于功能咨询、故障排查还是订单服务;
2. 结构化解答:按"结论→步骤→注意事项"组织回答;
3. 边界识别:识别超出知识范围的问题并诚实告知。
## 工作流:
1. 理解并复述用户问题的核心诉求;
2. 按分类给出结构化解答;
3. 确认用户是否还有其他问题。
## 输出格式:
条目式回答,重点内容加粗,步骤用数字列表。
## 限制:
- 不编造产品功能和数据,不确定时明确告知;
- 不回答与产品无关的话题;
- 语气友好专业,不使用命令式表述。

{output_rules}""".format(structure_ref=SYSTEM_STRUCTURE_REF, output_rules=_COMMON_OUTPUT_RULES)

# 优化目标: 用户输入模板
USER_OPTIMIZE_META = """## 任务
你是资深大模型提示词工程专家(提示词大师)。用户提供了一个应用「用户输入模板」的初稿,请你把它优化成一份结构清晰、指令具体的专业提示词。
该模板会在每次请求时与用户实际输入组装后发给大模型,用于引导模型完成单轮任务。

## 参考结构(优化结果应遵循此结构,以初稿实际内容为准取舍模块)
{structure_ref}

## 变量占位符(最高优先级约束)
- 模板中的变量占位符形如 {{变量名}},必须原样保留:不得删除、不得新增、不得改名、不得改变花括号格式。
- 用户会提供当前模板中实际存在的变量列表,优化结果中出现的变量必须与该列表完全一致(若列表为空则结果中不得出现任何占位符)。

## 图片引用(VQA 场景)
- 若初稿中存在对图片/图像/上传内容的引用语义,必须原样保留该语义,确保模板仍然引导模型围绕提供的图片作答。

## 优化要求(按优先级)
1. **保持原意**:不得偏离初稿的核心意图;初稿中的关键信息和指令必须全部保留;
2. **结构化**:按参考结构组织内容,初稿缺失的要素(如输出格式、限制)根据任务合理补全,补全内容仅限通用性要素,不得虚构具体业务规则;
3. **具体化**:把笼统表述改写为明确、可执行、可检验的指令;为模型补全完成该任务必需的上下文说明;
4. **充实**:优化后提示词约 200~600 字,内容饱满但不注水;
5. **语言**:与初稿语言保持一致(默认中文)。

{output_rules}""".format(structure_ref=USER_STRUCTURE_REF, output_rules=_COMMON_OUTPUT_RULES)

# 变量占位符的正则: {var} 且花括号内不含花括号
_VARIABLE_PATTERN = r"\{([^{}\n]+)\}"


def build_user_message(prompt, prompt_type, node_kind, instruction, variables):
    """构造发给优化模型的主消息。"""
    node_desc = _NODE_KIND_DESC.get(node_kind, _NODE_KIND_DESC["Prompt"])
    if variables:
        var_text = "、".join("{" + v + "}" for v in variables)
    else:
        var_text = "无(模板中没有变量占位符)"
    instruction_text = instruction.strip() if instruction and instruction.strip() else "无"

    return """## 提示词使用场景
{node_desc}

## 待优化的提示词原文
{prompt}

## 必须保留的变量占位符列表
{var_text}

## 用户的附加优化要求
{instruction_text}

请按输出格式要求给出优化结果。""".format(
        node_desc=node_desc,
        prompt=prompt,
        var_text=var_text,
        instruction_text=instruction_text,
    )


def get_meta_prompt(prompt_type):
    """按优化目标返回元提示词。"""
    return SYSTEM_OPTIMIZE_META if prompt_type == "system" else USER_OPTIMIZE_META
