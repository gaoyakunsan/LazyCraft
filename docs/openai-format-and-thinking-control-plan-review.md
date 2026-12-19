# 《大模型调用全面切换 OpenAI 格式 + 思考过程可控 + 对外 OpenAI 兼容 API 改造方案》评审意见

> 评审对象:`docs/openai-format-and-thinking-control-plan.md`(v1.1)
> 评审方式:结合源码逐条核实文档中的关键论断与 `file:line` 引用
> 状态:仅评审,未改动任何代码与文档
> 分支:api

---

## 总体评价

文档质量很高:大部分 `file:line` 引用准确,业界调研扎实,五个阶段的切分合理。核实通过的核心事实包括:

- vLLM 双模式开关 `openai_api`、env `LAZYLLM_OPENAI_API`、`--served-model-name lazyllm`、`/v1/` vs `/generate`(`base.py:11`、`vllm.py:69-140`)✅
- `forward` 按 `endswith('/v1/')` 分流、`_modify_parameters` 的 optional_keys 断言、URL 归一化正则只认 `v1`/`v1/chat/completions`(`trainablemodule.py:237-240, 531-640`)✅
- `hyperparameter → global_parameters → forward(**kw)` 注入链路(`lightengine.py:133-134`、`module.py:338`)✅
- 后端 `reasoning_content` 识别与 `<think>` 回包(`onlineChatModuleBase.py:116-131`)✅
- apikey / nginx(`^/(console/api|upload|api|v1|...)` 不含 `/openai`)/ cloud-service(仅 31340/31341 对外、vLLM 随机端口不发布)/ 前端各组件行号引用基本准确 ✅
- 阶段 D 的"back 反代 + 独立 `/openai` 前缀 + 复用 ApikeyService"方案方向正确 ✅

但存在 **2 个严重错误/遗漏**、若干中等偏差和风险缺口,评审通过前必须修正。

---

## 一、严重问题(直接影响方案正确性)

### 1. B2-2 落点推荐 `static_params` 是错的 —— 本地推理服务路径吃不到

文档 B2-2 建议 thinking 参数"**推荐放 static_params**(随 args 持久化,且两条路径都能吃到)"。这条结论与源码不符:

- `static_params` 只被 `make_online_llm` 消费(`engine.py:767-773`),`make_local_llm` 的签名里**根本没有 `static_params`**(`engine.py:368-377`)。
- 本地推理服务(`payload__model_source == "inference_service"`)在 `node_infer.py:188-224` 的 `_to_dict` 里**根本不写 `static_params`**,只写 `hyperparameter`。
- 而 `hyperparameter` 走 `lightengine.py:133-134 → globals['global_parameters'] → module.py:338 → forward(**kw)` 这条链路,**两条路径都经过**(在线、本地都包在 `LLM`/`ModuleBase` 里)。

**结论**:需求主场景正是"应用商店工作流调用 Qwen3-14B" = 本地推理服务,thinking 参数必须放 **`hyperparameter`**;放 `static_params` 会在本地路径静默丢失。B2-2 的推荐方向要反过来(或至少两处都写,本地路径靠 `hyperparameter`)。

### 2. C2 遗漏了关键的后端改动 —— 流式 `reasoning_content` 现在被静默丢弃

这是文档最大的一处遗漏。完整流式链路:

- 后端 `_stream_output` 对 thinking 写的是**独立队列**(`module.py:370-371`):

  ```python
  (FileSystemQueue.get_instance(cls) if cls else FileSystemQueue()).enqueue(...)
  ```

  即 `cls='think'` 时写入 `FileSystemQueue.get_instance('think')`,其 `sid` 是 `{sid}-think`(`queue.py:76`),与默认队列 `{sid}-__default__` 是**两个队列**。

- 流式消费方只读默认队列(`engine_executor.py:460-461`):

  ```python
  tid = lazyllm.FileSystemQueue().sid
  if value := lazyllm.FileSystemQueue()._dequeue(tid):
  ```

- 全库检索确认:**没有任何地方读 `get_instance('think')` 队列**(`lightengine.py:126`、`tools/common.py:21`、`webmodule.py:326` 都只读默认队列)。

**结论**:在当前 OpenAI 流式路径下,`reasoning_content`(cls='think')被写入一个**永远没人读的队列,直接丢弃**。这意味着:

- 文档 C2-1"优先消费 reasoning_content 分通道"**不成立** —— 前端根本拿不到这条分通道,除非**后端先改**:让 executor 同时读 `FileSystemQueue.get_instance('think')` 并作为独立 SSE 事件/通道下发。
- 这跟阶段 A 配 `--reasoning-parser`(把思考拆到 `reasoning_content`)存在**张力**:配了 parser → 思考走 'think' 队列 → 被丢弃 →"展示思考过程"这个功能反而更难做。展示思考必须二选一:
  1. 后端补读 'think' 队列并下发独立通道;
  2. 不配 parser、让 `<think>` 标签原样进正文走默认队列、由前端标签解析兜底。

文档没有把这两条路线的取舍讲清楚,需要在 C 阶段(或 A 阶段)明确。

---

## 二、中等偏差(需修正措辞/补充说明)

### 3. B2-4 / B3 的 "extra_body" 是概念偏差

在线模块是 `requests.post` + `data.update(kw)`(`onlineChatModuleBase.py:172`),**没有 OpenAI SDK 的 `extra_body` 概念**。所以:

- vLLM:`chat_template_kwargs: {...}` 是**顶层嵌套对象**,这个对;
- DashScope compatible-mode 的 `enable_thinking` 其实是**顶层参数**,不是 `extra_body.enable_thinking`;
- DeepSeek 的 `thinking: {type: disabled}` 也是**顶层**。

**结论**:矩阵里的**键名是对的**,但"extra_body 包装"这个说法要改成"顶层参数",并明确"vLLM 走嵌套 `chat_template_kwargs`,DashScope/DeepSeek 走顶层",避免实现时误套一层 `extra_body`。

### 4. 事实 #8 "key 只绑定 app_id" 表述不准

`ApiKey` 模型绑的是 `user_id` + `tenant_id`(逗号分隔,`apikey/model.py:52-53`),**不是 app_id**。app_id 只是 `/apikey/chat/<app_id>` 调用时的 URL 参数。文档 D3-2 方案①(沿用 key→用户→租户,可调租户内任意 Ready 服务)其实和现状一致,结论方向没问题,只是"只绑 app_id"这个前提描述要改。

### 5. A3 对 `model_list` `/v1/chat/interactive` 的关键性被高估

在 `CLOUD_SUPPLIER=lazyllm`(默认)路径下,推理服务 URL 来自 cloud-service 的 `m._url`(`serve.py:44-46`),即 `/generate`(legacy)或 `/v1/`(openai)。AMS 返回的是**带 `http` 的完整 URL**,所以 `service.py:341-346 / 667-674` 里 `"http" in endpoint` 分支直接取用,**不会拼接 model_list 的 endpoint**。`/v1/chat/interactive` 只在"endpoint 不含 http"的兜底分支才会被拼上。

**结论**:model_list 的 endpoint 改 `/v1/` 是**防御性改动**,不是严格阻塞项;但 A3-1 的 URL 归一化正则加固仍然是对的(要覆盖 `/generate` 和可能的裸 `ip:port` 拼接场景)。

---

## 三、风险缺口(文档应补充)

### 6. 【最重要】`payload__url` 持久化问题 —— A2"无需改动即可受益"对 canvas 节点不成立

文档 A2 引用的 `workflow_api.py:735-750 / 881-895 / 1026-1040` 其实是 **AI 助手/提示词优化旁路**,它们运行时才 `get_infer_model_service_by_name` 拉最新 URL,**确实**切 OpenAI 后自动受益。

但真正的 canvas 工作流节点不是这样:

- 配置时,`inference-service-select.tsx:188-197` 把 `payload__url = matchedService.url` 写进节点数据并**持久化**;
- 运行时 `node_infer.py:69` 直接 `get_data().get("payload__url")`,**不重新解析服务、不拉新 URL**。

切 OpenAI 后:

- 旧工作流的 `payload__url` 仍是 `/generate` 或旧的随机端口 → 服务重建/重启后这个 URL 直接失效;
- 新部署的 `/v1/` 需要用户**重新选择一次服务**才会更新到节点数据。

文档 A2 把两类路径混在一起说"无需改动即可受益",掩盖了 canvas 节点的**迁移策略**缺口。至少要补一条:运行时按 `payload__inference_service`(服务 id)重新解析 URL,或做数据迁移/旧 URL 兼容。

### 7. 需求(布尔复选框)与设计(三态 switch)的范围偏差

需求原文是"**是否包含思考过程复选框勾选项**"——布尔。文档 C1 升级成三态 `default/on/off`。三态在技术上更严谨(能处理 DeepSeek-V3.1 这类默认关的模型),但**扩大了范围**,且和"勾选后渲染思考过程"的直译语义有出入。建议评审时明确:是接受三态(需要同步跟产品确认 UI),还是先按布尔做(默认跟随模型、仅"开/关")。

### 8. OpenAI 格式下 `max_tokens` 语义

思考模型(如 Qwen3)在 OpenAI 格式下,思考 + 正文都计入 completion tokens。文档 B4-4 提到了 max_tokens 被思考占满的风险,但没提 vLLM 在思考模型下是否应改用 `max_completion_tokens`(以及它和 `max_tokens` 的兼容差异)。建议在阶段 A/B 联调清单里明确验证 `max_tokens` 字段在 openai server 下对 Qwen3 的实际行为。

### 9. LMDeploy / Lightllm / MindIE 框架边界

`LAZYLLM_OPENAI_API` 只影响 vLLM。文档 A4-2 只列了 embed/rerank/tts,没提 LMDeploy/Lightllm/MindIE 这三个 LLM 框架(它们在 `node_infer.py:206-212` 有 `max_new_tokens` 分支,仍走 `forward_standard`)。应在 A 阶段明确:这些框架**完全不受 openai 开关影响、继续 legacy standard 路径**,thinking 参数对它们无效需忽略(B2-7 已有忽略语义,但 A 阶段风险里应点名)。

---

## 四、评审焦点(按优先级)

1. **改 B2-2**:thinking 落点从 `static_params` 改为 `hyperparameter`(或至少两处都写,本地路径靠 `hyperparameter`)。
2. **补 C 阶段后端改动**:流式 thinking 要么后端读 `FileSystemQueue.get_instance('think')` 并下发独立通道,要么明确"不配 reasoning-parser、靠 `<think>` 标签走默认队列 + 前端解析"的路线,二选一写清楚。
3. **补 A 阶段迁移策略**:canvas 节点 `payload__url` 的持久化与重解析问题。
4. 评审确认三态 vs 布尔、以及 extra_body 措辞修正。
