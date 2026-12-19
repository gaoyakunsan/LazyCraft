#!/usr/bin/env python3
"""构建期补丁:TrainableModule 适配 vLLM OpenAI server 下的思考开关(chat_template_kwargs)。

背景(docs/openai-format-and-thinking-control-plan.md 阶段 A/B):
推理服务切到 vLLM OpenAI server 后,LLM 节点通过 hyperparameter 把
chat_template_kwargs: {"enable_thinking": false} 透传到 TrainableModule.forward()。
上游 LazyLLM 有两处需要适配:

1. URL 归一化:原正则只认 v1 / v1/chat/completions 结尾。AMS 返回的
   /v1/chat/interactive 不会归一成 /v1/,也就不会走 forward_openai。
   注意不能动 /generate 结尾的 legacy 地址:legacy server 不认 OpenAI 格式。

2. legacy 路径防御:forward_standard -> _modify_parameters 对未知参数有断言。
   LMDeploy/Lightllm/MindIE 等仍走 standard 路径的部署收到 chat_template_kwargs
   会直接 AssertionError,需要在进入 standard 分支前静默丢弃。

3. OpenAI 调用路径的 token 用量上报。在线模块只把用量记在它自己名下,不像 legacy 路径
   (TrainableModule._record_usage)那样向上报给 used_by 的节点;节点追踪面板的
   prompt/completion tokens 读的是上层节点的 id,不转记就一直是 0。
   流式且上游未返回 usage(记为 -1)时,与 legacy 路径一致按文本估算。

补丁幂等;目标代码块不存在时阻断构建,避免补丁悄悄失效。
"""
import sys

REL = "module/llms/trainablemodule.py"

PATTERN_URL = "re.sub(r'v1(?:/chat/completions)?/?$', 'v1/', url)"
NEW_URL = "re.sub(r'v1(?:/chat/(?:completions|interactive))?/?$', 'v1/', url)"

PATTERN_FORWARD = """        else:
            return self.forward_standard(__input, llm_chat_history=llm_chat_history, lazyllm_files=lazyllm_files,
                                         tools=tools, stream_output=stream_output, **kw)"""

NEW_FORWARD = """        else:
            # legacy /generate 协议(LMDeploy/Lightllm/MindIE 等)没有思考开关的传参通道,
            # 留给 _modify_parameters 会触发未知参数断言, 这里静默丢弃
            kw.pop('chat_template_kwargs', None)
            return self.forward_standard(__input, llm_chat_history=llm_chat_history, lazyllm_files=lazyllm_files,
                                         tools=tools, stream_output=stream_output, **kw)"""

PATTERN_OPENAI_RETURN = """        return self._openai_module.forward(__input, llm_chat_history=llm_chat_history, lazyllm_files=lazyllm_files,
                                           tools=tools, stream_output=stream_output, **kw)"""

NEW_OPENAI_RETURN = """        result = self._openai_module.forward(__input, llm_chat_history=llm_chat_history, lazyllm_files=lazyllm_files,
                                             tools=tools, stream_output=stream_output, **kw)
        self._propagate_openai_usage(result, __input, llm_chat_history)
        return result"""

PATTERN_STANDARD_DEF = """    def forward_standard(self, __input: Union[Tuple[Union[str, Dict], str], str, Dict] = package(),  # noqa B008
"""

NEW_USAGE_METHOD = """    def _propagate_openai_usage(self, result, __input, llm_chat_history):
        usage = globals['usage'].get(getattr(self._openai_module, '_module_id', None))
        if not isinstance(usage, dict) or 'prompt_tokens' not in usage:
            return
        if usage['prompt_tokens'] < 0 or usage['completion_tokens'] < 0:
            try:
                prompt_input = self._openai_module._prompt.generate_prompt(
                    input=__input, history=llm_chat_history, return_dict=True)
            except Exception:
                prompt_input = __input
            self._record_usage(str(prompt_input), result if isinstance(result, str) else '')
        else:
            self._record_usage_impl(usage)

"""

# (旧代码, 新代码, 新代码的幂等标记)
REPLACEMENTS = [
    (PATTERN_URL, NEW_URL, "(?:completions|interactive)"),
    (PATTERN_FORWARD, NEW_FORWARD, "kw.pop('chat_template_kwargs', None)"),
    (PATTERN_OPENAI_RETURN, NEW_OPENAI_RETURN, "self._propagate_openai_usage(result, __input, llm_chat_history)"),
    (PATTERN_STANDARD_DEF, NEW_USAGE_METHOD + PATTERN_STANDARD_DEF, "def _propagate_openai_usage("),
]

ROOTS = (
    "/usr/local/lib/python3.10/site-packages/lazyllm",
    "/opt/miniconda3/envs/lazyllm/lib/python3.10/site-packages/lazyllm",
    "/tmp/LazyLLM/lazyllm",
)

patched_files = 0
failed = False
for root in ROOTS:
    path = f"{root}/{REL}"
    try:
        src = open(path).read()
    except OSError:
        continue

    out, status = src, []
    for old, new, marker in REPLACEMENTS:
        if marker in out:
            status.append("already")
            continue
        if old not in out:
            status.append("anchor-missing")
            failed = True
            continue
        out = out.replace(old, new, 1)
        status.append("patched")

    if out != src:
        open(path, "w").write(out)
        patched_files += 1
    print(f"{'PATCHED' if out != src else 'SKIP(already patched)'}: {path} [{', '.join(status)}]")

if failed:
    print("ERROR: anchor not found, lazyllm source changed; update patches/patch_lazyllm_openai_thinking.py")
    sys.exit(1)
