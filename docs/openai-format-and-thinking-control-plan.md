# 大模型调用全面切换 OpenAI 格式 + 思考过程可控 + 对外 OpenAI 兼容 API 改造方案

> 版本:v1.4(2026-12-19,评审修复 + 部署机原地升级与真机验收,见十六节;十五节为首版实施记录)
> 评审记录:`docs/openai-format-and-thinking-control-plan-review.md`(关键论断已对照源码逐条核实)
> 状态:阶段 A/B/C/D 已实施并上线验收,阶段 E 的回归未全部覆盖(见 16.5);代码待提交
> 分支:api

---

## 一、背景与问题

### 1.1 现象
应用商店创建的工作流调用 Qwen14B(平台推理服务)时,输出一直携带 `<think>...</think>` 思考过程,无法控制。

### 1.2 根因(已定位)

调用链路:

```
前端画布节点(payload__* 字段)
  → DraftWorkflowRunApi(back/src/parts/app/workflow_api.py:218-246)
  → LazyConverter / node_creater(node_run/node_infer.py)
  → LightEngine NodeConstructor(back/LazyLLM/lazyllm/engine/engine.py:800-806)
  → make_local_llm → lazyllm.TrainableModule + setup_deploy_method(engine.py:368-377, 1057-1070)
  → TrainableModule.forward(trainablemodule.py:531-538)
```

根因有三个层面:

1. **vLLM 以 legacy 模式部署**。LazyLLM 的 vLLM 部署有个现成开关 `openai_api`
   (`back/LazyLLM/lazyllm/components/deploy/base.py:11`,环境变量 `LAZYLLM_OPENAI_API`,默认 False)。
   关闭时启动的是 `vllm.entrypoints.api_server`(legacy `/generate`),开启时才是
   `vllm.entrypoints.openai.api_server`(原生 `/v1/chat/completions`)。
   **docker-compose.yml 与 cloud-service/Dockerfile 均未设置该变量 → 现网全部走 legacy 模式。**

2. **调用格式是 LazyLLM 自有协议,不是 OpenAI 格式**。URL 不是 `/v1/` 结尾时走
   `forward_standard`(trainablemodule.py:560-592):请求体是
   `{prompt: <客户端拼好的整段 prompt 字符串>, stop, temperature, top_p, max_tokens}`,
   没有 messages 数组,**没有任何 `enable_thinking` / `chat_template_kwargs` 的传参通道**。

3. **Qwen3 系列默认 `enable_thinking=True`**,vLLM legacy 协议无法关闭,于是 `<think>` 原样返回。
   平台目前唯一的补救是提示词优化场景里用字符串后处理剥离
   (`workflow_api.py:1057-1076` `_extract_visible`),属于绕过而非控制。
   全库检索确认:`enable_thinking`、`chat_template_kwargs`、`extra_body` 在
   `back/src` 与 `back/LazyLLM/lazyllm` 中**零命中**。

补充:在线模型路径(`OnlineChatModule`)走 DashScope compatible-mode
(`/compatible-mode/v1/chat/completions`,supplier/qwen.py:50-53),参数透传通道存在
(`onlineChatModuleBase.py:172` `data.update(kw)`)但上层从未传 thinking 参数。

---

## 二、现状调研汇总(关键事实)

| # | 事实 | 位置 |
|---|------|------|
| 1 | vLLM 双模式开关 `openai_api`,默认 False,开启后 `--served-model-name lazyllm`、URL 结尾 `/v1/` | LazyLLM/components/deploy/vllm.py:69-80, 118, 133-140 |
| 2 | LazyLLM 客户端已支持 OpenAI 格式:URL 以 `/v1/` 结尾自动切 `forward_openai`(内部构造 `OnlineChatModule(source='openai', model='lazyllm', skip_auth=True)` 走标准 `/v1/chat/completions`) | trainablemodule.py:531-558 |
| 3 | OpenAI 格式下 thinking 参数透传通道已存在:`forward(**kw)` → `_openai_module.forward(**kw)` → `data.update(kw)` | trainablemodule.py:557-558;onlineChatModuleBase.py:154-195 |
| 4 | legacy 路径 `_modify_parameters` 有 optional_keys 断言,**结构性上无法塞新键**(改造关键阻碍) | trainablemodule.py:627-640 |
| 5 | cloud-service 是实际拉起 vLLM 的服务(InferServer,端口 31340),hypram 固定了昇腾稳定性参数 `tp=num_gpus, block_size=128, no-enable-chunked-prefill, no-enable-prefix-caching` | cloud-service/lazyllm/tools/infer_service/serve.py:132-202 |
| 6 | **vLLM 随机端口(30000-40000)未在容器发布,外部网络不通**;只有 31340/31341 对外 | docker-compose.yml:330-373 |
| 7 | nginx `location ~ ^/(console/api|upload|api|v1|...)` 已把 `/v1` 指向 Flask back —— 对外 `/v1/chat/completions` 原生路径有冲突 | docker/nginx/conf.d/default.conf |
| 8 | 平台已有完整 API key 鉴权体系(每用户 10 个、过期时间、状态机、Bearer 校验)。key 绑定 `user_id` + `tenant_id`(逗号分隔,`apikey/model.py:52-53`),`app_id` 只是 `/apikey/chat/<app_id>` 调用的 URL 参数;**没有绑定"推理服务(service_id)"的能力**,这是新增对外推理 API 需要补的 | back/src/parts/apikey/apikey_service.py:65-84;apikey_api.py:184-279 |
| 9 | 当前对外唯一 API `/apikey/chat/<app_id>` 是自定义格式,非 OpenAI 格式 | apikey_api.py:193-279 |
| 10 | 应用发布后对外暴露的是 LazyLLM RelayServer 自定义协议(base64+pickle、`<|lazyllm_delimiter|>` 流),非 OpenAI 格式 | lazyllm/module/servermodule.py:227-310;relay/server.py:83-160 |
| 11 | 前端"设置按钮弹窗"有两处入口,保存到 `payload__model_generate_control{temperature,top_p,max_tokens}` | front/.../online-model-picker.tsx:364-379, 163-172;inference-service-select.tsx:188-197, 142-151 |
| 12 | 弹窗组件支持 `type='custom'` 自定义模式,TTS 设置已走此模式 | front/.../model-settings-modal.tsx;online-model-picker.tsx:431-450 |
| 13 | 前端无任何 `<think>` / `reasoning_content` 渲染处理(全仓零命中),思考内容会原样累加显示或被静默吞掉 | flowRun.ts onChunk ~155-190;markdown-renderer/index.tsx |
| 14 | LazyLLM 在线模块流式已识别 `reasoning_content` 并打 `cls='think'` 标记;非流式会把 reasoning_content 包回 `<think>` | onlineChatModuleBase.py:116-117, 125-131 |
| 15 | `payload__model_generate_control` → LLMNode → node dict `static_params` + `hyperparameter` → LightEngine `global_parameters` → `module.py:338` 注入调用 kwargs,透传链路天然存在 | node_infer.py:148-224;lightengine.py:133-134;module/module.py:338 |
| 16 | URL 归一化正则只识别 `v1` / `v1/chat/completions` 结尾;`/v1/chat/interactive`(model_list 旧约定)、`/generate` 都会落 standard 路径 | trainablemodule.py:237-240;models_hub/model_list.py:460-714 |

---

## 三、总体设计

五个阶段,可独立发布、按序实施:

```
阶段A:推理服务切 OpenAI 格式(LAZYLLM_OPENAI_API=1 + 客户端适配)  ← 地基
阶段B:后端 thinking 参数透传链路(node dict → engine → 请求体)
阶段C:前端设置弹窗"是否输出思考过程"开关 + 思考内容渲染
阶段D:推理服务成功后对外提供标准 OpenAI 兼容 API(新功能)
阶段E:回归、旁路调用点收口、文档
```

核心思路:**复用 LazyLLM 现成的 OpenAI 能力(事实 #1/#2/#3),而不是新写一套调用层**;
对外 API **复用 ApikeyService 鉴权 + back 反代 vLLM**,规避事实 #6/#7 的网络与路径问题。

---

## 四、阶段 A:推理服务调用切 OpenAI 格式

### A1. 打开 cloud-service 的 OpenAI 部署开关

- **文件**:`docker-compose.yml`(cloud-service 服务段,约 330-373 行 entrypoint / environment)
- **改动**:为 cloud-service 增加环境变量 `LAZYLLM_OPENAI_API=1`。
- 备选(更精细):在 `cloud-service/lazyllm/tools/infer_service/serve.py:132-202`
  构造 `deploy_method((deploy.vllm, hypram))` 时在 hypram 中显式传 `openai_api=True`,
  做成 AMS 请求参数可控(按模型/按服务粒度灰度)。**推荐做成可配置 + 默认开**,
  便于出问题时按服务回滚到 legacy。

### A2. 生效后的自动行为(无需改代码,需验证)

开启后:
- vLLM 以 `vllm.entrypoints.openai.api_server` + `--served-model-name lazyllm` 启动;
- TrainableModule 拿到的 URL 变为 `http://ip:port/v1/`;
- `forward` 检测 `endswith('/v1/')` 自动走 `forward_openai`,请求体变成标准 messages 格式;
- **AI 助手旁路调用点**(`workflow_api.py:735-750, 881-895, 1026-1040`,运行时实时拉取服务 URL)
  无需改动即可受益;**canvas 工作流节点不自动受益**——`payload__url` 是选择服务时持久化的,
  需按 A5 迁移策略处理。

### A3. 需要适配的点

| 改动点 | 位置 | 说明 |
|--------|------|------|
| URL 归一化正则加固 | `back/LazyLLM/lazyllm/module/llms/trainablemodule.py:237-240` | 现正则只认 `v1`/`v1/chat/completions` 结尾。若 AMS(sensecore supplier)返回 `/v1/chat/interactive` 结尾 URL,不会归一也不会切 OpenAI。需将正则扩展为识别 `v1/chat/completions` / `v1/chat/interactive` / 裸 `v1` 并统一归一为 `/v1/`;或按 `CLOUD_SUPPLIER=lazyllm` 分支保证 endpoint 恒为 `http://ip:port/v1/` |
| model_list endpoint 修正(防御性,非阻塞) | `back/src/parts/models_hub/model_list.py:460-714` | 评审核实:`CLOUD_SUPPLIER=lazyllm` 下 AMS 返回带 http 的完整 URL,`"http" in endpoint` 分支直接取用,**不会拼接 model_list 的 endpoint**;`/v1/chat/interactive` 仅在"endpoint 不含 http"的兜底分支被拼上。故 LLM 条目 endpoint 改 `/v1/` 是防御性改动,可延后;A3-1 的 URL 归一化正则加固保留(需覆盖 `/generate` 与裸 `ip:port` 拼接场景) |
| 启动校验 | `LazyLLM/components/deploy/vllm.py:17, 131` | `verify_vllm_openai_func` 已存在,确认 cloud-service 侧同步(两份 vllm.py 几乎相同,需同步修改或确认只改 cloud-service 份即可) |
| `served-model-name` 映射 | `LazyLLM/components/deploy/vllm.py:118` | 固定为 `lazyllm`。`forward_openai` 内 `model='lazyllm'` 与之配对(trainablemodule.py:540-557),**内部自洽**;但阶段 D 对外 API 时对外 model 名需做映射(见 D 节) |
| 部署期 reasoning-parser | `cloud-service/lazyllm/tools/infer_service/serve.py:132-202`(hypram) | 对思考型模型在 hypram 追加 `--reasoning-parser <name>`,把思考内容拆到标准 `reasoning_content` 通道(vLLM 50+ 解析器:deepseek_r1、qwen3 等)。按模型元数据自动选型(见 B0),业界标准做法(开关层/解析层分离) |

### A4. 阶段 A 风险点

1. **全局影响**:开关打开后**所有** vLLM 部署模型都切 OpenAI server。需回归验证:
   - 昇腾环境 vllm-ascend 0.11.0 的 OpenAI server 与现有 patches
     (`cloud-service/patches/patch_vllm_ascend_sampler.py` 等)兼容性;
   - 近期固化的稳定性参数(block_size=128、no-enable-chunked-prefill、no-enable-prefix-caching)
     在 openai server 模式下同样生效(hypram 传递路径不变,理论无影响,需实测首条推理、长 prompt 两个历史崩点场景)。
2. **embedding/rerank/tts 类服务**:AMS `model_list` 中非 LLM 服务 endpoint 是 `/generate`,
   切换后行为需分类处理(建议**只对 LLM 类开 OpenAI**,embed/rerank 保持现状,通过 A1 备选的按框架/按类型传参实现)。
3. **回滚方案**:开关回退即回到 legacy,无数据迁移;但切换瞬间在跑的服务不重启不受影响,新部署才生效。
4. **LMDeploy / Lightllm / MindIE 框架边界**(v1.2 补):`LAZYLLM_OPENAI_API` 只影响 vLLM。
   这三个框架(`node_infer.py:206-212` 有 `max_new_tokens` 分支)**完全不受开关影响,继续 legacy
   standard 路径**,thinking 参数对它们无效,按 B2-7 语义静默忽略。

### A5. canvas 节点 `payload__url` 持久化与迁移策略(v1.2 新增,评审最重要缺口)

**问题**(已对照源码核实):
- 配置时:`inference-service-select.tsx:121,183` 把 `payload__url = matchedService.url` 写进节点数据并**持久化**;
- 运行时:`node_infer.py:69` 直接 `get_data().get("payload__url")`,**不重新解析服务、不拉新 URL**;
- 切 OpenAI 后,旧工作流的 `payload__url` 仍是 legacy `/generate`(甚至旧的随机端口),用户必须**重新选择一次服务**才会更新;
- **附带暴露现存隐患**:服务重启后 vLLM 随机端口漂移,旧 `payload__url` 本来就会失效(legacy 模式下已存在,只是未暴露)。

**修法**(推荐①):
1. 运行时按 `payload__inference_service`(服务 id)重新解析最新 URL(`node_infer.py:58-75` 的
   `_to_local_infer_data` 改为调 `get_infer_model_service_by_id` 实时取),持久化的 `payload__url`
   仅作降级兜底;顺带根治端口漂移问题。
2. 备选:提供数据迁移(发布/加载工作流时检测 legacy URL 并重写),但无法覆盖服务重启漂移,不推荐单独使用。

**回归要求**:切换开关前后,已保存的旧工作流(不重新编辑节点)直接运行,必须正常出答案。

---

## 五、阶段 B:后端 thinking 参数透传链路

目标:把前端"是否输出思考过程"的值,从前端一路传到模型请求体。

### B0. 模型思考能力元数据(业界共识做法,前置依赖)

> 依据:FastGPT(`reasoning`/`reasoningEffort`/`reasoningEffortList`)、Cherry Studio(`controls{kind}`)、
> OpenRouter(模型元数据 `mandatory`)三家一致做法——**能力声明放模型元数据,UI 与后端按元数据渲染,不做运行时探测**。

- **文件**:`back/src/parts/models_hub/model_list.py`(内置模型清单各条目)
- **改动**:每个 LLM 模型条目增加字段:
  ```python
  "thinking": {
    "type": "none" | "toggle" | "always",   # none=不思考; toggle=可开关; always=思考不可关(如 DeepSeek-R1 系)
    "kwarg": "enable_thinking" | "thinking" | None,   # 对应 chat_template_kwargs 键名 / extra_body 键名
    "parser": "qwen3" | "deepseek_r1" | None,          # 部署期 --reasoning-parser 选型(阶段 A)
    "default": True | False | None,                    # 模型默认是否思考(Qwen3=True, DeepSeek-V3.1=False)
  }
  ```
- 该元数据同时驱动:阶段 A 部署参数、阶段 B 参数映射、阶段 C 前端 UI(隐藏/置灰)。

### B1. 参数落点与数据结构

前端保存位置(与现有 `temperature/top_p/max_tokens` 同级):

```
payload__model_generate_control: {
  payload__temperature, payload__top_p, payload__max_tokens,
  payload__enable_think: 'default' | 'on' | 'off'   ← 新增,三态(v1.2 修订,UI 首版可呈现为复选框,见 C1-1)
}
```

### B2. 改动点清单

| # | 改动点 | 位置 | 说明 |
|---|--------|------|------|
| B2-1 | LLMNode 解析新字段 | `back/src/parts/app/node_run/node_infer.py:148-170`(LLMNode.__init__ 取 generate_control 处) | 读取 `payload__enable_think`(缺省 `'default'`,不传参,旧草稿兼容) |
| B2-2 | 并入 node dict | `node_infer.py:188-224`(_to_dict)| **放 `hyperparameter`**(v1.2 修正,评审核实:原推荐的 `static_params` 是错的——`_to_dict` 只在 `model_source=="online_model"` 分支写 `static_params`(node_infer.py:200),`make_local_llm` 签名无此参数(engine.py:368-377);而 `hyperparameter` 在 LLMNode.__init__:158-163 对两条路径无条件设置,经 `lightengine.py:133-134 → global_parameters → module.py:338 → forward(**kw)` 注入,**本地/在线都经过**。需求主场景正是本地推理服务) |
| B2-3 | local OpenAI 路径透传 | `back/LazyLLM/lazyllm/module/llms/trainablemodule.py:540-558`(forward_openai) | `chat_template_kwargs: {...}` 经 `forward(**kw)` → `_openai_module.forward` → `data.update(kw)` 以**顶层嵌套对象**进入 vLLM 请求体(正是 vLLM 要求的位置)。注入链路 engine.py:1057-1070 → lightengine.py:133-134 → module/module.py:338 已核实存在,主要是加字段名映射 |
| B2-4 | online 在线路径透传 | `back/src/parts/app/node_infer.py:206-212` 附近 + `LazyLLM/.../onlineChatModuleBase.py:154-195` | **都是顶层参数**(v1.2 措辞修正:lazyllm 是裸 `requests.post` + `data.update(kw)`,无 OpenAI SDK 的 extra_body 包装概念):vLLM 用嵌套对象 `chat_template_kwargs: {...}`;DashScope compatible-mode 的 `enable_thinking` 是顶层键;DeepSeek 的 `thinking: {type: ...}` 也是顶层键。注意"OpenAI SDK 文档里的 extra_body"只是 SDK 把非标准参数提升为顶层 HTTP 字段的包装方式,底层请求体并无 extra_body 这一层 |
| B2-5 | 关闭思考时的输出清洗 | `back/src/parts/app/workflow_api.py:1057-1076`(_extract_visible) | 参数控制生效后,该后处理保留为兜底(模型不受控时仍剥);注意**避免双重剥离导致正文丢失**(剥离逻辑幂等即可) |
| B2-6 | 旁路调用点同步 | `workflow_api.py:735-750, 881-895, 1026-1040`(AI 代码/提示词助手、提示词优化);`inferservice/test_chat.py` + `test_llm.json` 模板;`evaluation/service.py:777` | 这些点直接构造 TrainableModule/OnlineChatModule,需同样传 thinking 参数(至少提示词优化沿用"关闭思考",AI 助手默认关闭) |
| B2-7 | legacy 路径防御 | `trainablemodule.py:627-640`(_modify_parameters) | 不改断言(阶段 A 后 LLM 主路径不再走 standard);但对仍在 standard 路径的调用(如 LMDeploy/Lightllm/MindIE 框架),需决定:框架不支持 thinking 参数时忽略该字段并在文档注明 |
| B2-8 | 按模型族映射适配器 | 新增(建议 `node_run/thinking_adapter.py`) | 统一开关 → 各模型族实际参数的映射矩阵,按 B0 元数据分派,见 B3 |
| B2-9 | 切换模型时清理残留参数 | `node_infer.py` LLMNode + 前端 OnlineLLM.ts reset 列表 | **Chatbox 踩坑教训**:从支持思考的模型切到不支持的模型时,必须剥离残留的思考参数(请求侧统一兜底,不能只靠 UI 隐藏),否则请求报错或行为异常 |
| B2-10 | 下游辅助节点剥思考 | 问题改写(QuestionRewrite)、分类、参数抽取等辅助 LLM 节点 | **FastGPT 先例(`reserveReason=false`)**:辅助调用把历史里的 reasoning_content 剥掉再送模型,避免思考污染、浪费 token |

### B3. 按模型族的参数映射矩阵(业界调研后修订)

> **关键结论:`enable_thinking` 不是 vLLM 标准参数,而是塞给模型 chat 模板(jinja)的变量——
> 能否关思考完全取决于该模型模板里有没有这个开关。业界无统一参数名,必须按模型族适配。**
> 参考:RAGFlow 的映射矩阵单测(`qwen3_thinking_payload_test.go`)是最佳模板。

| 模型族 | thinking 元数据 | 关闭思考的实际参数 | 备注 |
|--------|----------------|-------------------|------|
| Qwen3 系列(Qwen3-14B 等) | `toggle`, kwarg=`enable_thinking`, default=true | vLLM:请求体顶层嵌套对象 `chat_template_kwargs: {"enable_thinking": false}`;DashScope 在线:顶层键 `enable_thinking: false` | 平台主场景,默认开所以必须显式关 |
| DeepSeek-V3.1 / V3.2(混合思考) | `toggle`, kwarg=`thinking`, default=false | vLLM:顶层嵌套对象 `chat_template_kwargs: {"thinking": false}`;DeepSeek API:顶层键 `thinking: {"type": "disabled"}` | **键名与 Qwen3 不同** |
| DeepSeek-R1 / R1-Distill-Qwen-7B/14B/32B | `always` | ❌ 参数关不掉(模板无开关,传未知变量被 jinja 静默忽略) | 降级手段:① 部署期 `--reasoning-parser deepseek_r1` 拆通道,前端折叠/隐藏;② 后处理剥 `<think>`;均属"不展示"而非"不思考",思考仍消耗 max_tokens(前端弹窗需提示) |
| DeepSeek-V3 / V2.5、在线 deepseek-chat | `none` | 不需要 | 前端隐藏开关;后端不传参数 |
| 非思考通用模型(Qwen1.5 等) | `none` | 不需要 | 传参数一般被模板安全忽略,但仍不传为宜 |

**前端开关语义升级为三态**(业界共识:区分"意图"与"请求参数",参考 Dify/OpenRouter):

| 前端值 | 行为 |
|--------|------|
| default(默认,跟随模型默认) | 不传思考参数,模型行为由自身模板默认决定 |
| on(开启思考) | 按 B3 矩阵传开启参数 |
| off(关闭思考) | 按 B3 矩阵传关闭参数;`always` 型模型后端忽略并在 UI 置灰提示 |

`always` 型模型(R1 系)业界三种处理范式任选:**OpenRouter 式**(元数据 mandatory → 前端隐藏关闭控件)、
**Ollama 式**(降级不报错)、**vLLM 式**(只拆通道)。我们采用 OpenRouter 式为主 + parser 拆通道为辅。

### B4. 阶段 B 风险点

1. **hyperparameter 注入合并语义**(v1.2 修订,thinking 落点已定为 `hyperparameter`):
   它经 `global_parameters → forward(**kw)` 注入,`chat_template_kwargs` 是嵌套 dict,
   需验证 `data.update(kw)`(在线路径,onlineChatModuleBase.py:172)与
   `_modify_parameters`(本地 standard 路径)的合并语义中该键不被覆盖/不被 optional_keys 断言拒绝。
2. **单节点试运行**(`NodeRunStreamApi`,workflow_api.py:299+)与整图运行走同一 LLMNode,理论上自动覆盖,需回归。
3. **应用发布版本兼容**:节点 data 随 publish 打包(apps.ts exportAppConfig/importApp),
   旧版本导入的应用缺 `payload__enable_think` → 后端缺省 False 兜底。
4. **思考内容长度与 max_tokens 语义**(v1.2 补):开启 thinking 后思考+正文都计入 completion tokens,
   `max_tokens`(默认 4096)可能被思考占满导致正文为空 —— 建议开启思考时后端做下限保护或前端弹窗提示。
   另需在 A/B 联调清单中验证 openai server 下 Qwen3 对 `max_tokens` 的实际行为,以及是否需改用
   `max_completion_tokens`(及两者兼容差异)。

---

## 六、阶段 C:前端改造

### C0. 后端前置:打通流式思考通道(v1.2 新增,评审最大遗漏,必须先做)

**现状**(已对照源码核实):流式 `reasoning_content` 被**静默丢弃**——
- 写入端:`module.py:369-371` `_stream_output` 在 `cls='think'` 时写入**独立队列**
  `FileSystemQueue.get_instance('think')`(其 `sid` 为 `{sid}-think`,queue.py:76,与默认队列 `{sid}-__default__` 是两个队列);
- 消费端:`engine_executor.py:459-461` **只读默认队列**;
- 全库检索:**没有任何代码读 `get_instance('think')` 队列**。

即:配置 `--reasoning-parser` 后思考确实被拆到独立通道,但该通道在后端就断了,前端永远收不到。
**"前端优先消费 reasoning_content 分通道"必须以本节后端改动为前提。**

**改动**:
| # | 改动点 | 位置 | 说明 |
|---|--------|------|------|
| C0-1 | executor 补读 think 队列 | `engine_executor.py:447-461` 流式消费循环 | 同时 dequeue `FileSystemQueue.get_instance('think')`,与默认队列分开处理 |
| C0-2 | 独立 SSE 事件下发 | `engine_executor.py` SSE 输出处 + 前端 `infrastructure/api/base.ts` ssePost onChunk | 新增独立事件(参照 Dify 的 `reasoning_chunk`:`{reasoning, node_id, is_final}`),**不把思考混进正文流**;下游编排节点才能引用/丢弃 |
| C0-3 | 非流式路径对齐 | 已有行为,确认即可 | 非流式 lazyllm 会把 reasoning_content 包回 `<think>` 写入正文(onlineChatModuleBase.py:125-131),与 C2 的标签兜底解析天然兼容,无需改动 |

**路线决策**(评审指出的二选一,定为):**配 `--reasoning-parser` + 后端补读 think 队列下发独立通道为主线**;
`<think>` 标签解析仅作兜底(parser 未配/模型直吐标签/非流式回包场景)。理由:关闭思考靠
`chat_template_kwargs` 参数,**不依赖 parser**,阶段 A 不受影响;独立通道比标签解析健壮。

### C1. 设置弹窗增加"是否输出思考过程"开关

| # | 改动点 | 位置 | 说明 |
|---|--------|------|------|
| C1-1 | 弹窗加思考控制(数据三态 + UI 首版复选框) | `front/app/components/taskStream/elements/_foundation/components/form/field-item/components/model-settings-modal.tsx` | **数据结构用三态** `enable_think?: 'default' \| 'on' \| 'off'`,默认 'default'(不传参数,向前兼容不被需求框死);**UI 首版按需求原文做复选框**:不勾=default(跟随模型默认)、勾选=off(关闭思考输出,即本次需求痛点);`on`(强制开启)作为二期换 Segmented 时启用,数据结构不用动。**需产品确认 UI 形态**(评审焦点 4) |
| C1-2 | 保存回调 | `online-model-picker.tsx:163-172`(handleSettingsSave)、`inference-service-select.tsx:142-151` | `onChange({ payload__model_generate_control: { ..., payload__enable_think } })` |
| C1-3 | 选中模型时默认值初始化 | `online-model-picker.tsx:355-359`(Cascader onChange 内硬编码) | 初始化对象补 `payload__enable_think: 'default'` |
| C1-4 | 来源切换时重置 | `OnlineLLM.ts:74-84`(切换模型来源时重置 payload 列表) | 新字段加入 reset 列表,避免残留旧值 |
| C1-5 | (可选)节点面板 boolean 项 | `infrastructure/api/universeNodes/OnlineLLM.ts:20-190` / `LocalLLM.ts:53-68` | 若还想在节点面板(非弹窗)露出开关,按 `payload__stream` 的写法在 config__parameters **末尾**追加。**强烈建议追加到末尾**,见 C3 风险 1 |
| C1-6 | 按模型元数据渲染 UI | 前端模型清单消费处(在线模型列表 + 推理服务模型列表 API) | 消费 B0 的 thinking 元数据:`none` → 隐藏开关;`always` → 置灰 + tooltip"该模型思考过程不可关闭,仅支持折叠展示";`toggle` → 正常三态,并可显示模型默认值。业界先例:OpenRouter mandatory 隐藏控件、FastGPT 按元数据渲染 |

### C2. 思考内容渲染

| # | 改动点 | 位置 | 说明 |
|---|--------|------|------|
| C2-1 | 流式分通道识别 | `front/app/components/taskStream/logicHandlers/flowRun.ts` onChunk(~155-190)、单节点 `exec-solo-act.ts:217` | **前提:C0 后端改动已完成**(否则前端拿不到分通道,现状下 think 队列被静默丢弃)。优先消费 C0-2 的独立 SSE 事件;同时做 `<think>` 标签兜底识别(parser 未配/模型直吐标签/非流式回包场景) |
| C2-2 | 折叠展示 | `front/app/components/base/markdown-renderer/index.tsx` 或新建 ThinkBlock 组件 | 折叠区块:"思考中…"(进行中,展开+自动滚动)→"已思考 (X.Xs)"(完成收起);记录 started_at/ended_at 计时(Open WebUI 先例);灰色小字号正文 |
| C2-3 | SSE 流式半包处理 | flowRun.ts onChunk | `<think>` 标签可能跨 chunk 断裂,需做缓冲/状态机(enter/exit 思考态),不能逐 chunk 正则 |
| C2-4 | `<think>` 兜底解析健壮性 | 同上 | 业界三大事故教训必须规避:① 未闭合标签修复(工具调用/截断打断时补全,Dify think_tags.py 先例);② 剥标签**贪心到最后一个 `</think>`**(RAGFlow StripThinkTrailing);③ 支持多段 think 块(Open WebUI issue #33202 只折叠第一段的 bug) |

### C3. 阶段 C 风险点

1. **config__parameters 下标敏感(最高风险)**:
   - `SharedModel.ts:46-59` 按下标引用 LocalLLM 的 config__parameters `[0][1][2][4][6]`;
   - `OnlineLLM.ts:96-137` watch.children 用位置数组按索引替换参数;
   - `scope/panel.tsx:108-133` 对 parameter-extractor 用 `params[2]` 下标替换;
   - watch extend 数组长度(9 项)必须与 config__parameters 长度一致。
   **在数组中间插入新项会错位破坏以上逻辑** → 一律追加到末尾并同步补 `{}`、核对上述三处。
2. LocalLLM 节点当前未注册(`infrastructure/api/universe.ts` 中被注释),画布实际只有 OnlineLLM;
   本地推理服务在 OnlineLLM 里通过 `model_source='inference_service'` 分支覆盖,
   开关入口做在 online-model-picker + inference-service-select 两个保存回调即可全覆盖(事实 #11/#12)。
3. 旧草稿/导入应用缺新字段:所有读取处 `?? false` 兜底;草稿 hash 校验(draft_workflow_not_sync)对旧草稿需容错。
4. agent 对话(`/conversation/{id}/run`)与推理服务测试(`/infer-service/test/{id}/run`)是独立协议,
   本阶段开关不覆盖,需在文档/UI 上明确边界(如 tooltip 注明仅工作流节点生效)。

---

## 七、阶段 D:对外提供标准 OpenAI 兼容 API(新功能)

### D1. 需求

模型推理服务部署成功(Ready)后,提供标准 OpenAI 格式端点供外部系统调用:
`POST <host>/openai/v1/chat/completions`,请求/响应/流式均为 OpenAI 规范。

### D2. 方案:back 新增路由 + 反代 vLLM(推荐)

```
外部系统 ──Bearer apikey──> nginx ──> Flask back(新路由 /openai/v1/chat/completions)
                                          │ 1. ApikeyService.check_api_key 鉴权+租户绑定
                                          │ 2. body["model"] → 反查推理服务(Ready)→ AMS endpoint
                                          │ 3. requests.post(vLLM endpoint + /v1/chat/completions, stream=True)
                                          └─ 4. 透传 SSE / 拼装 OpenAI 响应
```

选这个方案的理由:
- vLLM 动态端口不对外(事实 #6),**必须**有平台侧反代,back 是现成的收敛点;
- 复用 ApikeyService 的 key 生命周期/状态机/租户校验(事实 #8),避免再造鉴权;
- 规避 nginx `/v1` 路径冲突(事实 #7)—— 用独立前缀 `/openai/v1/...`。

### D3. 改动点清单

| # | 改动点 | 位置 | 说明 |
|---|--------|------|------|
| D3-1 | 新增 OpenAI 兼容路由 | `back/src/parts/inferservice/`(新文件如 `openai_api.py`)或 `parts/apikey/` | `POST /openai/v1/chat/completions`;不做 `@login_required`,改用 `Authorization: Bearer <key>`(参照 apikey_api.py:210-222 的校验写法) |
| D3-2 | 鉴权增强:绑定推理服务 | `back/src/parts/apikey/`(模型/服务表加关联) | key 现绑定 `user_id`+`tenant_id`(事实 #8 v1.2 修正)。方案①:**沿用现状能力**("key→用户→租户",调用该租户内任意 Ready 推理服务)——即无需模型改动,首版成本比原估更低;方案②:key 绑定指定 service_id 列表(更严,二版) |
| D3-3 | model 名 → 服务映射 | 新增映射逻辑 + `inferservice/service.py:645-676` | 对外 `model` 参数取真实模型名(如 `Qwen3-14B`),back 反查该租户 Ready 的推理服务拿 AMS endpoint;多服务同名时取最新/指定。**注意 vLLM 侧 `--served-model-name lazyllm`**:转发时把 body 里的 model 重写为 `lazyllm` |
| D3-4 | 流式透传 | 新路由内 | `stream=true` 时逐行透传 vLLM SSE(`data: {...}`),保持 OpenAI chunk 结构;非流式透传 JSON。注意 Flask 下用 generator response,禁用本地缓冲 |
| D3-5 | thinking 参数 | 同路由 body | 直接透传 `chat_template_kwargs`/`extra_body`(vLLM 原生支持),外部调用方即获得与工作流一致的思考控制能力 |
| D3-6 | nginx 路由 | `docker/nginx/conf.d/default.conf` | `^/(console/api|api|v1|...)` 规则会吃掉 `/openai` 吗——不会(前缀不含 openai),但需确认新增 `/openai` 前缀落入 proxy 到 back 的 location(现有正则 `^/(console/api|upload|api|v1|files|inspect|openapi)` 不含 `/openai`,**需显式加 `openai`** 进该正则或新增 location) |
| D3-7 | 错误格式 OpenAI 化 | 同路由 | 401/404/503 等错误体按 OpenAI `{"error": {"message", "type", "code"}}` 格式返回;服务非 Ready 时返回明确错误 |
| D3-8 | 用量审计(可选) | `parts/cost_audit` | 对外调用计入用量/成本统计 |
| D3-9 | 前端管理界面 | 推理服务详情页 | 「API 调用」面板:对外调用地址 + model 名 + 鉴权引导 + 示例代码,详见 D6 |

### D4. 备选方案(不推荐,记录原因)

- **nginx 直反代 vLLM**:vLLM 端口动态且未发布,nginx 无法静态配置;要发布 vLLM 端口段则破坏网络隔离与鉴权。否决。
- **改造 RelayServer 加 `/v1/chat/completions`**(lazyllm/module/servermodule.py):那是"应用发布"的协议层,与"推理服务"是两个对象;且 pickle 协议栈改动风险大。否决(应用级对外 API 是另一个独立需求,本期不做)。

### D5. 阶段 D 风险点

1. **鉴权模型变化**:`/openai/...` 不走 Flask-Login 会话而是 Bearer key,是平台第一个纯 key 鉴权的推理端点,需重点测:过期 key、跨租户 model 访问(必须 403/404)、key 禁用后即时生效。
2. **endpoint 实时性**:AMS endpoint 不落库、实时查询(service.py:149-212);服务刚 Ready/正在重启时查询竞态 → 需处理 endpoint='unknown' 的 503 语义。
3. **cloud-service 侧鉴权弱**(services.py:124-128 仅查字典,back 调用等于默认 token):对外 API 全部经 back 反代,不直接暴露 cloud-service,风险可控;但建议后续给 back→cloud-service 加固定 token。
4. **流式兼容性**:外部 SDK(OpenAI python SDK 等)对 chunk 格式敏感,`usage`、`finish_reason`、`[DONE]` 终止符需与 vLLM 行为对齐并回归测试。
5. **并发与配额**:对外调用无平台内会话管控,建议首版加并发限流/每 key 速率限制,避免打崩昇腾推理实例(结合历史上 vllm-ascend 的稳定性教训)。

### D6. 前端改造设计(v1.2 补充)

**原则:前端只做"信息展示 + 引导",地址拼装、模型映射、鉴权全部由后端/网关收敛,前端不接触任何内网拓扑。**

#### D6.1 入口与信息架构

复用现有两个页面,不新增一级页面:

```
推理服务平台(inferenceService,已有)
  └─ 服务详情/列表操作区 ── 新增「API 调用」入口(服务 Ready 后可用)
                              ├─ 调用信息面板(地址/模型名/鉴权)
                              ├─ 代码示例(curl / Python / Node)
                              └─ 快捷跳转 API Key 管理

个人设置 → API Key 管理(已有,apikey 页面)
  └─ 增强:key 用途说明 + 创建引导(不改变现有 key 生命周期逻辑)
```

对外调用是"推理服务的属性",挂在服务详情下最符合心智;API Key 已有完整管理页(key 生命周期/状态机不动,只加引导文案)。

#### D6.2 「API 调用」面板(核心)

服务 Ready 后展示,做成服务详情页的 Tab 或卡片区块:

```
┌─ 对外 API 调用 ────────────────────────────────────────┐
│ 状态: ● 服务运行中,对外调用已就绪                        │
│                                                        │
│ 调用地址   https://<host>/openai/v1/chat/completions [复制] │
│ 模型名     Qwen3-14B                               [复制]   │
│           ⓘ model 参数取平台模型名,平台自动映射到本服务     │
│                                                        │
│ 鉴权方式   Header: Authorization: Bearer <API Key>       │
│           还没有 API Key? [前往创建]                     │
│                                                        │
│ 示例代码   [curl] [Python] [Node.js]   ☑ 流式           │
│ ┌────────────────────────────────────────────┐         │
│ │ curl https://<host>/openai/v1/chat/completions \      │
│ │   -H "Authorization: Bearer $API_KEY" \               │
│ │   -d '{ "model": "Qwen3-14B",                         │
│ │         "messages": [{"role":"user","content":"你好"}],│
│ │         "stream": true,                               │
│ │         "chat_template_kwargs": {"enable_thinking":   │
│ │                                   false} }'           │
│ └────────────────────────────────────────────┘  [复制]  │
│                                                        │
│ 思考过程控制  ⓘ 思考型模型可在请求体传 enable_thinking    │
│               模型不支持关闭时参数会被忽略                │
└────────────────────────────────────────────────────────┘
```

要点:
1. **调用地址用 `window.location.origin` 拼接**,绝不展示后端返回的内网 AMS endpoint/随机端口;
2. **模型名**展示平台模型名(对外 `model` 参数取值),注明"平台自动映射到当前服务"(映射在后端 D3-3);
3. **示例代码三选一切换 + 流式开关**:勾选"流式"切换为 `stream: true` 版本(openai SDK `stream=True`);示例保留 `chat_template_kwargs: {"enable_thinking": false}` 一行并注释,与工作流节点的思考开关能力呼应;
4. **鉴权区**只放说明 + 跳转链接,**不在服务详情页直接创建 key**——key 管理保持单一入口;文案注明"同一把 key 也可调用工作流应用 API"。

#### D6.3 API Key 管理页增强(轻量)

| 改动 | 说明 |
|------|------|
| 列表"用途/描述"说明 | key 可用于:① 工作流应用调用(现有)② 推理服务 OpenAI API(新增) |
| 创建弹窗引导 | 创建成功后一次性展示密钥(现有行为保留),补充"调用示例见推理服务详情 → API 调用" |
| 不新增字段 | 首版鉴权是租户级(D3-2 方案①),key 与服务的绑定二期再做,届时创建弹窗才加"可调用范围"选项 |

#### D6.4 数据流与接口设计

前端 API 层新增 1 个查询接口(`infrastructure/api/`,与现有 inferservice 接口同文件):

```
GET /infer-service/<service_id>/openapi-info
→ { enabled: true, status: "Ready", path: "/openai/v1/chat/completions",
    model_name: "Qwen3-14B", thinking: {type: "toggle", kwarg: "enable_thinking"} }
```

- `path` 只是路径模板,前端拼 `window.location.origin + path`;
- `thinking` 元数据复用 B0 的模型清单元数据(后端透出),驱动示例代码是否含思考控制参数及说明文案;
- 该接口**不返回内网 endpoint**,前端永远接触不到真实 vLLM 地址。

组件拆分建议:`ApiCallPanel`(容器)/ `EndpointCopy`(地址+复制)/ `CodeExample`(示例 tabs,状态:框架 × 流式)/ `AuthGuide`(鉴权说明);复制交互复用平台现有 copy 组件。

#### D6.5 状态与边界情况

| 状态 | 展示 |
|------|------|
| 服务 Pending | 面板置灰,"服务启动中,就绪后可对外调用" |
| 服务 Failed/停止 | 置灰 + "启动服务后可用" + 启动按钮 |
| Ready | 完整面板 |
| 无 API Key | 面板正常展示,鉴权区高亮引导创建 |
| 权限 | 仅租户内可见(走现有页面权限,不加新权限点) |
| 存量旧服务(开关上线前部署,仍是 legacy `/generate`) | 后端 `openapi-info.enabled=false` → 显示"该服务需重启以启用 OpenAI 格式" + 重启按钮(衔接阶段 A 的存量服务问题) |

#### D6.6 与现有功能的边界(防混淆)

- 推理服务现有"测试对话"弹窗(`chatModal.tsx`)走平台内部协议,与对外 API 无关,**不改**;面板加一行说明:"平台内测试走内部通道;本面板地址供外部系统直接调用";
- 与应用商店的"发布应用 + API 调用"(调工作流)是两个对象,面板文案不混用措辞。

#### D6.7 涉及文件与工作量

| 文件 | 改动 |
|------|------|
| `front/app/(appLayout)/inferenceService/` 详情/列表页 | 新增「API 调用」面板入口与组件 |
| `front/infrastructure/api/`(inferservice 相关 ts) | 新增 `openapi-info` 查询接口与类型 |
| apikey 管理页 | 仅文案与引导增强 |
| 复用 | Switch/Collapse/copy 组件;本页为纯展示,ssePost 不涉及 |

预估 2-3 天(不含后端接口)。

---

## 八、阶段 E:收口

1. **旁路调用点统一收口**(B2-6 全量清单):workflow_api 三个 AI 助手、test_chat、evaluation。
2. **`_extract_visible` 与参数控制的职责划分**:参数控制为主、字符串剥离为兜底,确保幂等。
3. **文档**:对外 API 使用文档(端点、鉴权、model 映射、thinking 参数、流式示例)。
4. **回归清单**:
   - [ ] Qwen3-14B 推理服务:开关开/关 × 流式/非流式 × 整图运行/单节点试运行
   - [ ] 非思考模型(如 Qwen1.5-110B-Chat):传 enable_thinking=false 不报错、输出正常
   - [ ] 在线模型(Qwen/DashScope):extra_body 包装生效
   - [ ] embedding/rerank 服务:切换后不受影响
   - [ ] 旧草稿/已发布应用导入:缺字段容错
   - [ ] 昇腾历史崩点场景:首条推理、长 prompt(block_size/chunked-prefill 参数在 openai server 模式下仍生效)
   - [ ] 对外 API:OpenAI python SDK 调用(流式/非流式)、错误码格式、跨租户 403
   - [ ] SharedModel/资源面板引用 config__parameters 下标的组件不回归
   - [ ] **(v1.2)旧工作流不重新编辑节点直接运行**:验证 A5 的 URL 运行时重解析生效
   - [ ] **(v1.2)流式思考独立 SSE 事件**:C0 后 thinker 队列内容不再丢失、前端折叠块正常展示
   - [ ] **(v1.2)`max_tokens` 行为**:openai server 下 Qwen3 思考+正文对 completion tokens 的实际消耗,确认是否需 `max_completion_tokens`

---

## 九、实施顺序与工作量预估

| 阶段 | 内容 | 依赖 | 预估 |
|------|------|------|------|
| A | OpenAI 格式切换(开关 + URL/model_list 适配) | 无 | 2-3 天(含昇腾回归) |
| B | thinking 参数透传(后端) | A | 2-3 天 |
| C | 后端流式通道打通(C0)+ 前端开关 + think 渲染 | B(联调) | 4-5 天(v1.2 新增 C0 后端改动约 1 天;流式状态机是主要工作量) |
| D | 对外 OpenAI API | A | 3-4 天(含鉴权与 SDK 回归) |
| E | 收口 + 回归 + 文档 | 全部 | 2 天 |

## 十、待确认问题(评审时定)

1. **切换粒度**:全局切 `LAZYLLM_OPENAI_API=1`,还是按服务灰度(AMS hypram 传参)?建议灰度开关 + 默认开。
2. **embed/rerank/tts 是否一并切 OpenAI 格式**?建议本期只切 LLM。
3. **对外 API 首版鉴权粒度**:租户级(key 可调租户内所有 Ready 服务)还是服务级绑定?建议首版租户级。
4. **思考控制默认值**:新节点默认 `default`(跟随模型默认)还是 `off`?建议 `default`(不传参数,行为与模型自身默认一致,最不意外)。
5. 前端开关是否还需要在节点面板(config__parameters)露出,还是仅设置弹窗?建议仅弹窗(需求原文即弹窗)。
6. **`always` 型模型(R1 系)是否需要软开关逃生舱**(Cherry Studio 的 `/no_think` 追加式提示控制)?建议首版不做,仅 parser 拆通道 + 前端折叠。
7. **(v1.2)思考控制 UI 形态**:数据结构已定为三态(`default/on/off`),UI 首版是否按需求原文做复选框(勾选=关闭思考,二期再换 Segmented 露出 `on` 档)?建议是,需产品确认(见 C1-1)。

---

## 十一、业界开源项目调研结论(2026-12)

> 调研范围:推理框架与网关层(vLLM、SGLang、Ollama、llama.cpp、LiteLLM、OpenRouter、one-api/new-api)
> + 闭源 API 参照(OpenAI、Anthropic、Gemini、DashScope、DeepSeek)
> + 应用层项目(Dify、FastGPT、Open WebUI、LobeChat、RAGFlow、Cherry Studio、Chatbox、n8n、LangChain)。
> 均基于官方文档与 GitHub main 分支源码实读。

### 11.1 推理框架/网关层对比

| 项目 | 开关参数(是否思考) | 解析参数(思考在哪) | 不可关模型(R1 类)策略 |
|---|---|---|---|
| vLLM | `chat_template_kwargs.{enable_thinking\|thinking}`(随模板) | `--reasoning-parser`(启动期,50+ 解析器) | 只拆通道,无法关闭 |
| SGLang | 同 vLLM + 请求级 `separate_reasoning`、`stream_reasoning` | `--reasoning-parser` | 只拆通道 |
| Ollama | 一等参数 `think`(bool 或 low/medium/high) | 内建 | **降级到最低思考强度,不报错**;`/api/show` 能力自描述 |
| llama.cpp | `--reasoning on\|off`、`reasoning_effort=none`、`chat_template_kwargs` | `--reasoning-format` | `--reasoning-budget 0` 提前截断 |
| LiteLLM | 归一化 `reasoning_effort`(none=关) | 自动归一为 `reasoning_content` | `drop_params` 丢弃不支持参数 |
| OpenRouter | 统一 `reasoning: {effort, exclude}` | 自动归一 | 模型元数据 **`mandatory: true` → 前端隐藏关闭控件** |
| one-api/new-api | 无统一参数,按渠道透传 | 透传 | 依赖客户端适配(最薄弱层,即我们现状) |

**闭源趋势**:思考强制开启成为常态——Anthropic 新模型 `{type:"disabled"}` 直接 400;Gemini 3 只能调 thinkingLevel;DeepSeek 已把 deepseek-chat/reasoner 双模型命名退役改为单模型 + `thinking.type` 开关;OpenAI 原始思维链从不回传只给摘要。

**业界收敛出的 4 种正交机制**:① 模板层开关(是否思考);② 解析层(思考放哪);③ 思考预算/强度(budget_tokens/thinkingBudget/effort);④ 输出裁剪(OpenRouter `exclude`、Anthropic `display:omitted`——思考照常发生但不回传)。

### 11.2 应用层项目对比

| 项目 | UI 形态与语义 | 后端映射 | 关键先例 |
|---|---|---|---|
| **Dify** | LLM 节点 Switch"分离思考输出"(`reasoning_format: tagged/separated`),真正开关在模型插件层 | 通义→`enable_thinking`、DeepSeek→`thinking.type`,关闭时清理非法参数 | 独立 SSE 事件 `reasoning_chunk` + `reasoning_content` 输出变量;流式未闭合 `<think>` 修复 |
| **FastGPT** | 能力声明放模型元数据(`reasoning`/`reasoningEffort`/`reasoningEffortList`),UI 按声明渲染 | 经网关 `reasoning_effort` | 辅助节点剥历史 reasoning(`reserveReason=false`) |
| **RAGFlow** | 每请求 `Thinking *bool`,按模型路由 | **映射矩阵按模型族写死并加单测**:Qwen3+vLLM→`chat_template_kwargs.enable_thinking`(默认 false);DeepSeek→`thinking.type` | 剥标签贪心到最后一个 `</think>`(`StripThinkTrailing`) |
| **Cherry Studio** | 选择="意图"(`default/none/auto/effort`),模型声明 `controls{kind}` | 端点 wire profile 白名单编码 | 本地后端不支持时 `/no_think` 软开关兜底;发送时快照防竞态 |
| **Chatbox** | 输入框下拉 off+低/中/高 | 硬编码模型 id/前缀矩阵;请求侧统一剥离残留参数 | **切换模型必须清理残留思考参数**(线上事故教训);判定支持与否不信模型自报 capability |
| **Open WebUI** | 每模型 `reasoning_tags` + 用户级开关 | 8 对默认标签解析 + `reasoning_content/reasoning/thinking` 三通道归一 | 折叠块"Thought for X seconds" + 计时;多段 think 块 bug(#33202) |
| **LobeChat** | 模型面板常驻档位条 | 逐模型 resolver | 不可关模型:省略参数 + `display:omitted`(开关语义保留);`messages.reasoning` 独立持久化 |
| n8n | 复用 Vercel AI SDK `reasoning` option | 模型目录声明支持性 | **换模型自动移除 reasoning 配置** |

### 11.3 业界共识十条(本方案已逐条吸收)

1. **拆两个语义**:"是否让模型思考"(请求参数)与"是否展示思考"(渲染)分开控制;
2. **能力声明放模型元数据**,UI/后端按元数据渲染(→ B0);
3. **映射矩阵按模型族写死 + 单测**(→ B3, RAGFlow 模板);
4. **思考走独立通道**:输出变量 `content`+`reasoning_content` 分开、SSE 独立事件(→ C2);
5. **下游辅助节点默认剥思考**(→ B2-10);
6. **必须有 `<think>` 流式兜底解析**:未闭合修复 + 贪心剥标签 + 多段支持(→ C2-4);
7. **展示层折叠块 + 计时**(→ C2-2);
8. **切换模型清理残留参数**(→ B2-9);
9. **不可关模型元数据标注,前端置灰/隐藏而非运行时报错**(→ B0/C1-6);
10. **thinking budget 后置**:我们 vLLM+DashScope+DeepSeek 组合先做"开关+档位",budget 预留字段。

**主要来源**:vLLM Reasoning Outputs 官方文档、SGLang separate_reasoning 文档、Ollama thinking capabilities 文档、LiteLLM reasoning_content 文档、OpenRouter reasoning-tokens 文档、Cherry Studio `provider-registry/docs/reasoning-control.md`、Chatbox `docs/technical/reasoning-control.md`、DashScope 深度思考文档、DeepSeek thinking_mode 文档、Dify/FastGPT/RAGFlow/Open WebUI/LobeChat/n8n GitHub 源码。

---

## 十二、v1.1 修订摘要

相对 v1.0 的变化(均源自 DeepSeek 适配分析 + 业界调研):

1. **新增 B0**:模型清单增加 thinking 元数据(`type/kwarg/parser/default`),作为三个阶段的共同前置;
2. **B3 重写**:从"单一 enable_thinking 语义"升级为**按模型族映射矩阵**(Qwen3/V3.1/R1 系/非思考模型),前端开关升级为**三态**(default/on/off);
3. **阶段 A 新增**:部署期按元数据自动加 `--reasoning-parser`(开关层/解析层分离);
4. **B2 新增**:B2-8 映射适配器、B2-9 切换模型清理残留参数、B2-10 下游辅助节点剥思考;
5. **C1/C2 升级**:元数据驱动 UI 渲染(C1-6)、`reasoning_content` 优先通道 + `<think>` 三大兜底健壮性(C2-4)、折叠块计时;
6. **待确认问题更新**:Q4 改为三态默认值,新增 Q6(R1 软开关逃生舱)。

---

## 十三、v1.2 修订摘要(吸收评审意见)

评审来源:`docs/openai-format-and-thinking-control-plan-review.md`,关键论断已逐条对照源码核实后采纳:

| # | 修订 | 对应评审意见 | 严重度 |
|---|------|------------|--------|
| 1 | **B2-2 反转**:thinking 参数落点从 `static_params` 改为 **`hyperparameter`**;B2-1/B2-3/B2-4/B4-1 连带更新(已核实 `static_params` 仅 online 路径写入且仅 `make_online_llm` 消费,本地路径吃不到;`hyperparameter` 两条路径都经过) | 评审一.1 | 严重 |
| 2 | **新增 C0 后端前置**:打通流式思考通道(现状 `cls='think'` 写入独立队列但零消费方,静默丢弃);executor 补读 + 独立 SSE 事件;路线定为"parser+独立通道为主线、`<think>` 标签解析为兜底" | 评审一.2 | 严重 |
| 3 | **新增 A5 canvas 节点 URL 迁移策略**:`payload__url` 选择时持久化、运行时不重解析;修法为运行时按服务 id 重解析(顺带根治端口漂移);A2 表述改为"旁路自动受益、canvas 需迁移" | 评审三.6 | 高 |
| 4 | B3/B2-4 措辞修正:去掉 extra_body 包装概念,lazyllm 裸 HTTP 下均为顶层键 | 评审二.3 | 中 |
| 5 | 事实 #8 修正:key 绑定 `user_id`+`tenant_id`,非 app_id;D3-2 方案① 实为沿用现状,首版成本更低 | 评审二.4 | 中 |
| 6 | model_list endpoint 改 `/v1/` 降级为防御性改动(非阻塞) | 评审二.5 | 中 |
| 7 | A4 新增风险 4:LMDeploy/Lightllm/MindIE 不受开关影响、继续 legacy 路径、thinking 参数忽略 | 评审三.9 | 中 |
| 8 | C1-1 调整为"数据三态 + UI 首版复选框(勾选=关闭思考)",`on` 档二期,需产品确认;新增待确认问题 Q7 | 评审三.7 | 中 |
| 9 | B4-4 与回归清单补充 `max_tokens`/`max_completion_tokens` 行为验证 | 评审三.8 | 低 |
| 10 | 阶段 C 工作量 3-4 天 → 4-5 天(含 C0 后端改动);新增 3 条回归项(URL 重解析、SSE 独立事件、max_tokens) | 评审连带 | 低 |
| 11 | **新增 D6 前端改造设计**:阶段 D「对外 OpenAI API」的前端方案——推理服务详情页「API 调用」面板(地址/模型名/鉴权引导/示例代码,含思考控制参数)、API Key 管理页引导增强、`openapi-info` 查询接口、状态边界与存量服务迁移提示;D3-9 由"可选"转为正式设计项 | 需求补充 | — |

---

## 十五、v1.3 实施记录(2026-12-19)

> ⚠️ **v1.4 说明**:本节是首版实施记录,未经运行验证。代码评审与真机验收发现下列条目与实际不符,
> 已在 v1.4 修正,**以十六节为准**:A1(开关永不触发)、A3 部署期 parser(选型不全)、A5(反查永不命中)、
> B2-6(在线分支被误改)、C2("运行面板自动覆盖"不成立)、D3-3(停止的服务导致 500)、
> D3-4(流式 500)、D3-6("已移除 openai"不属实,且 nginx 未 reload)、15.5(curl 示例不可用)、15.6。

按本方案完成开发,改动清单与设计条目对应关系如下。

### 15.1 阶段 A

| 条目 | 实际改动 |
|------|---------|
| A1 | `cloud-service/.../serve.py`:vLLM 框架且 `LAZYLLM_INFER_OPENAI_API`(默认开)时 hypram 传 `openai_api=True`;`docker/docker-compose.yml` cloud-service 显式加 `LAZYLLM_INFER_OPENAI_API: "1"`。回滚:环境变量置 0 |
| A3 | `back/LazyLLM/.../trainablemodule.py:239`:URL 归一化正则扩展为 `v1(?:/chat/(?:completions|interactive))?/?$`;**故意不处理 `/generate` 结尾**(legacy 服务归一会把 OpenAI 格式请求打到 legacy server,必须保持原样) |
| A3(部署期 parser) | `serve.py` 新增 `_reasoning_parser_for()`:Qwen3/QwQ→qwen3、DeepSeek-R1→deepseek_r1,以 `options_keys` 追加 `reasoning-parser=<name>`(parse_options_keys 逐项加 `--`,故用 `key=value` 形式) |
| A5 | `node_infer.py` `_to_local_infer_data`:运行时以 `payload__jobid` 反查 `infer_model_services`(注意:该字段存的是 **job_id 不是服务表 id**,前端级联叶子值为 job_id)→ `get_infer_model_service_by_id` 实时取 AMS endpoint;失败回退持久化 `payload__url`。对所有 InferNode 子类生效,AMS 不可达时自动降级,行为兼容 |

### 15.2 阶段 B

| 条目 | 实际改动 |
|------|---------|
| B0 | `model_list.py` 新增 `_THINKING_EXPLICIT_META` + `get_model_thinking_meta()`:显式表(Qwen3-14B/32B/AWQ、QwQ-32B/AWQ)+ 按模型族规则推导(Qwen3→toggle、QwQ/R1系→always、V3.1/V3.2→toggle thinking、其余→none)。自建/微调模型按名称包含匹配(如 finetune-Qwen3-14B-xxx 命中 Qwen3 规则) |
| B2-8 | 新文件 `back/src/parts/app/node_run/thinking_adapter.py`:`build_local_thinking_kwargs`(→ `chat_template_kwargs`,仅 toggle 且 on/off 时返回参数)、`build_online_thinking_kwargs`(→ DashScope 顶层 `enable_thinking` / DeepSeek 顶层 `thinking:{type}`)。单测通过:default/none/always 一律返回 `{}`(即 B2-9 请求侧清理天然实现) |
| B2-1/2 | `LLMNode.__init__` 读 `payload__enable_think`(缺省 `'default'`);`inference_service` 来源时将 `chat_template_kwargs` 并入 `hyperparameter`(两条路径都经过,见 v1.2 B2-2 论证);`online_model` 时在线参数并入 `_to_dict` 的 `static_params`(已核实 `data.update(self._static_params)` 顶层透传) |
| B2-7 | `trainablemodule.py forward()`:standard 分支入口 `kw.pop('chat_template_kwargs')`,legacy 路径(LMDeploy/Lightllm/MindIE)静默忽略,避免 `_modify_parameters` 断言崩溃 |
| B2-5 | `_extract_visible` 保留为兜底(仅剥前导 think 块,幂等,未改) |
| B2-6 | workflow_api:AI 代码/提示词助手 4 处 `filter(query)`/`llm(query)`、提示词优化 `_stream_generate` 均按 `build_local_thinking_kwargs('off', model_name)` 传参(**仅本地 TrainableModule 路径**,在线旁路不动避免向第三方 API 传未知参数);`_build_llm` 返回值扩为三元组 |

### 15.3 阶段 C

| 条目 | 实际改动 |
|------|---------|
| C0-1/2 | `engine_executor.execute_stream_task`:双队列消费(默认队列 + `get_instance('think')`),思考段以**内联 `<think>...</think>` 标记**进入同一文本流(模拟测试通过:多段/交错/未闭合收尾)。**设计偏差说明**:未采用独立 SSE 事件(reasoning_chunk),因为现有 chunk_event 通道是纯文本增量,独立事件需要改 ssePost 协议 + flowRun + exec-solo-act 三处前端管线;而 C2 本就要求 `<think>` 标签状态机兜底,复用同一解析器风险更小。代价:调试历史/回流数据里含 think 标签(与模型直吐标签的现状一致),展示层已解析不受影响 |
| C1-1/2/3 | `model-settings-modal.tsx`:`ModelSettings` 增加三态 `enable_think`,UI 复选框(勾选=off 关闭思考,不勾=default),`thinkingMeta` prop 驱动:none 隐藏 / always 置灰+提示;两个保存回调与模型选择初始化均带 `payload__enable_think` |
| C1-6 | 新文件 `front/infrastructure/utils/thinking-meta.ts`:与后端同规则的客户端元数据推导(两处规则需保持同步,后续可改为接口下发) |
| C2 | 新文件 `markdown-renderer/think-block.tsx`:`splitThinkSegments`(多段配对/未闭合 open/零标签零开销)+ `ThinkBlock`(思考中展开/完成收起/手动切换优先);`markdown-renderer/index.tsx` 重构为分段渲染。运行面板(any-type-preview)与单节点试运行、agent 对话框均走此渲染器,自动覆盖 |
| C1-4 | **未改 OnlineLLM.ts reset 列表**:切换模型时 Cascader onChange 已整体覆盖 `payload__model_generate_control`(含新字段);切换供应商保留生成参数为既有行为,不因本需求改变 |

### 15.4 阶段 D

| 条目 | 实际改动 |
|------|---------|
| D3-1 | 新文件 `back/src/parts/inferservice/openai_api.py`:`POST /openai/v1/chat/completions`(Bearer 鉴权,不走 login)、`GET /openai/v1/models`(租户模型列表)、`GET /infer-service/<id>/openapi-info`(前端面板数据源,login 鉴权)。`urls.py` 注册模块 |
| D3-2 | 方案①:key→user→tenant 校验(复用 `ApikeyService.check_api_key` + 租户归属判断),零表改动 |
| D3-3 | `_find_tenant_service_by_model`:按 group.model_name 精确/同名匹配(含微调 key),同名取最新;转发时 body.model 重写为 `lazyllm`(served-model-name),非流式响应回写为请求的 model 名 |
| D3-4/7 | 流式逐 chunk 透传(`X-Accel-Buffering: no`);错误统一 OpenAI `{"error":{message,type,code}}` 格式;legacy 服务(非 `/v1/` 结尾)返回 503 提示重启以启用 OpenAI 格式(衔接 D6.5) |
| D3-6 | nginx:两个 server 块各新增 `location ~ ^/openai/(.*)$` rewrite 到 `/console/api/openai/$1`(**实际发现所有 RESTful 路由挂在 console blueprint `/console/api` 前缀下**,通用正则转发不 rewrite 会 404);通用组中的 `openai` 已移除避免抢先匹配。`nginx -t` 验证通过 |

### 15.5 前端阶段 D(D6)

- 新文件:`front/app/(appLayout)/inferenceService/platform/api-call-modal.tsx` + `api-call.module.scss`;服务行(仅 localLLM)新增「API」按钮(Ready 可用),面板含:状态 Tag、调用地址(origin+path,复制)、模型名(复制)、Bearer 鉴权说明 + 跳转 API Key 管理页(`/Tags`)、curl/Python/Node 示例 × 流式开关、思考控制提示(按 openapi-info 的 thinking 元数据)。
- 服务行按钮 disabled 条件为非 Ready;legacy 存量服务在面板内提示"需重启以启用 OpenAI 格式"。

### 15.6 验证情况

已做(本机无运行时依赖,以静态+单测为主):
- 全部改动文件 `py_compile` 通过;
- `get_model_thinking_meta` / thinking_adapter 映射矩阵单测通过(B3 全部分支);
- URL 归一化正则 6 组用例通过(`/generate` 保持不变);
- C0 双队列循环并发模拟测试通过(think→content 标记配对、未闭合收尾);
- `<think>` 前端解析器 6 组边界用例通过(多段/未闭合/空块/前缀文本);
- nginx 配置容器内 `nginx -t` 通过。

**待真机回归**(需部署环境,对应八节清单):Qwen3-14B 开关×流式矩阵、昇腾 openai server 兼容性、OpenAI SDK 调用对外 API、旧工作流 URL 重解析、vllm-ascend 历史崩点。

### 15.7 已知取舍与遗留

1. **B2-10(辅助节点剥历史思考)未实现**:思考默认关闭场景下输出不含 think,历史污染仅存在于"开启思考且模型直吐标签"的组合;留待按真实数据决定是否加历史清洗。
2. **C2-2 计时("已思考 X.Xs")未实现**:需要 flowRun 跨 chunk 记录时间戳,首版折叠块无计时。
3. thinking 元数据前后端各一份(规则同步维护),后续可由 `openapi-info`/模型接口统一下发。
4. C0 内联标记方案使调试历史/回流数据含 `<think>` 标签(现状模型直吐时亦如此)。
5. D3-8 用量审计、key↔服务绑定(方案②)按方案留二期。

---

## 十六、v1.4 评审修复与真机验收记录(2026-12-19)

十五节的首版实现经代码评审发现 2 个致命问题和 4 个会直接报错的 bug;修复后在部署机
(昇腾 910B4 ×6,vllm 0.11.0 + vllm-ascend 0.11.0,Qwen3-14B TP=2)完成原地升级与真机验收。
本节是最终实现的准绳,与十五节冲突处以本节为准。

### 16.1 评审发现并已修复

| # | 问题 | 修复 |
|---|------|------|
| 1 | **OpenAI 开关永不触发**:`serve.py` 以 `job.framework == 'vllm'` 为条件,而平台启动服务时不传 framework(恒为 `auto`) | `_build_infer_module()`:先由 AutoDeploy 解析部署器,仅当解析结果是 vLLM(`m._deploy_type is lazyllm.deploy.Vllm`)时补 `openai_api=True` 与 `--reasoning-parser`。embedding(Infinity)、VLM(LMDeploy) 等不受影响 |
| 2 | **运行时重解析是死代码**:`payload__jobid` 存的是 AMS endpoint 而不是任务号,`infer_model_services.job_id` 从不写入 | 节点新增 `payload__service_id`(前端选择服务时写入);后端按 服务 id → 服务名 + 空间 解析(`node_infer.py`),解析不到回退 `payload__url` |
| 3 | 对外 API 流式 500:反代函数流式分支返回 `Response`,调用方按二元组解包 | `_proxy_chat_completions` 统一返回 `(payload, status)` |
| 4 | `/openai/v1/models` 用了不存在的列 `created_at` | 改为 `created_time` |
| 5 | 最新的同名服务已停止时 500(KeyError) | 只取启动过的服务(gid 非空),最新实例不可用则顺延旧实例,全部不可用返回 503 |
| 6 | 参数校验错误、未知异常不是 OpenAI 格式;鉴权失败信息带 `400 Bad Request:` 前缀 | 端点内统一转 `{"error": {message, type, code}}` |
| 7 | 「API 调用」面板的 curl 示例:JSON 带注释、思考参数写在顶层 | 示例改为合法 JSON + 嵌套 `chat_template_kwargs`;Python / Node 示例补 `extra_body` |
| 8 | AI 代码助手的在线分支被误加 `chat_template_kwargs`;且只有第一次调用关了思考 | 在线分支还原为不传参;本地路径三次调用(过滤 / 生成代码 / 抽取参数)都带参数 |
| 9 | 在线模型选择器没把 `enable_think` 传进弹窗,重开即丢 | 已补;弹窗改为每次打开时按已保存值初始化 |
| 10 | 思考折叠块没覆盖画布运行面板(`MarkdownRenderer` 只在文本含图片时使用) | `multi-panel.tsx`、`result-panel.tsx`、`any-type-preview`:含 `<think` 的文本输出改走 `MarkdownRenderer` |
| 11 | think 队列运行前不清空,可能把上一轮残留下发 | `execute_sync_task` / `execute_stream_task` 开头清空 think 队列 |
| 12 | legacy 服务上勾选「关闭思考」静默无效 | 设置弹窗提示「当前推理服务仍是旧版接口部署,此开关暂不生效」 |
| 13 | 模型名规则过宽(`Qwen3-Embedding` 被判成可开关)且大小写敏感 | 先排除向量 / 重排 / 多模态 / 语音 / 代码模型,匹配不区分大小写;前后端两份规则的单测用例对齐 |
| 14 | `--reasoning-parser` 选型缺 DeepSeek-V3.1 / V3.2 | 已补,并排除非对话模型 |
| 15 | 前端 `splitThinkSegments` 的类型错误、半包标签闪现、孤立闭合标签、实体转义标签不识别 | 已修;流式生成时扣住末尾半截标签 |
| 16 | AI 评估接口未按 B2-6 处理 | AI 评估器调用关闭思考(被评测模型不处理) |
| 17 | LazyLLM 子模块里的未提交修改(重新 clone 即丢) | 改为构建期补丁 `back/patches/patch_lazyllm_openai_thinking.py`,在 `Dockerfile` 末尾应用 |

### 16.2 验收中新发现并已修复

| # | 问题 | 修复 |
|---|------|------|
| 1 | **端口漂移不自愈**:服务地址只在引擎构建时解析一次;服务重启后,调试中的引擎、已发布应用的引擎仍连旧端口;重启后首次「启用调试」会复用已发布引擎留下的旧节点 | `engine_executor.py`:启动引擎时清理进程缓存里的同名推理服务节点;按引擎 id 记录构建时各服务地址(进程级注册表);每次运行前重新解析,变了就替换节点地址并重建引擎 |
| 2 | **节点 token 用量显示 0**:OpenAI 调用路径下用量只记在在线模块自己名下,没有像 legacy 路径那样上报给节点 | LazyLLM 补丁:调用返回后把用量转记到 TrainableModule 及其上层节点;流式且上游未返回 usage 时按文本估算(与 legacy 一致) |
| 3 | **cloud-service 存量 bug**:vLLM 专用参数(`block_size`、`--no-enable-chunked-prefill`、`--no-enable-prefix-caching`)无条件传给所有部署器,Infinity / LMDeploy 实例化即 `AssertionError`,embedding / VL 服务起不来 | 基础参数与上游一致(仅 launcher / log_path / tp),vLLM 专用参数在解析到 vLLM 后再补 |
| 4 | nginx 配置改了但没 reload,`/openai/*` 一直落到前端 404 页 | 已 reload;部署步骤见 16.4 |
| 5 | `openai_api.py` 漏了 `Resource` 导入(会让 API 进程起不来) | 已补;在镜像内跑单测时发现 |
| 6 | 推理服务选择器按服务 id 匹配到了服务组(两者 id 相同),把节点字段刷空 | 只匹配叶子节点 |
| 7 | 老节点(无服务 id、地址失效)打开画布被清空;调试中打开、关闭调试后不对齐;服务未就绪时打开画布会清空绑定 | 按 服务 id → 叶子值 → 服务名 匹配;列表就绪时、画布由只读变为可编辑时各对齐一次;带服务身份但不在就绪列表里的节点保留绑定 |
| 8 | 前端 `Dockerfile` 运行阶段 `yarn global add pm2` 走默认源,当前网络不可达 | 镜像源配置上移到 base 阶段 |

### 16.3 真机验收结果

| 验收项 | 结果 |
|--------|------|
| vLLM 以 OpenAI server 启动 | 约 2 分钟 Ready;`served-model-name=lazyllm`、`reasoning_parser=qwen3`、`block_size=128`、chunked prefill / prefix caching 关闭均生效 |
| 思考开关 × 流式矩阵(工作流节点) | 关闭:流式 / 非流式均无 `<think>`;默认 / 开启:均有;整图运行与单节点一致 |
| 存量应用不重新编辑直接运行 | 「问答助手」节点里存的是失效端口,修复前运行即失败,修复后成功。失效 legacy 地址(有 / 无服务 id)、当前地址三种组合均通过 |
| 端口漂移自愈 | 真实重启服务验证,三种场景(调试中的引擎、已发布引擎、重启后首次启用调试)均自动重建并成功 |
| 对外 API | 模型列表、非流式 / 流式 × 开关、裸模型名路由、OpenAI 官方 Python SDK 端到端均通过;流式首字节 0.1–0.15 秒,`[DONE]` 正常;401 / 400 / 404 错误体为 OpenAI 格式 |
| 「API 调用」面板 | legacy 服务提示重启;OpenAI 模式下三种示例代码正确,面板内的 curl 示例原样执行成功 |
| 画布界面 | 设置弹窗勾选 / 取消经自动保存(8 秒防抖)落盘;运行面板生成中显示「思考中…」,完成后收起为一行预览;关闭思考时没有折叠块 |
| token 用量 | 运行记录由 0 / 0 恢复(流式实测 72 / 231) |
| 自动化测试 | 后端 pytest 68 项、前端 jest 16 项通过 |

### 16.4 部署说明

- **当前在跑的镜像**
  - 后端 `lazycraft/lazycraft-back:openai-20261219-full`、前端 `lazycraft/lazycraft-front:openai-20261219-full`(`docker/.env`):按正式 Dockerfile 全量构建。相对原镜像只有 8 个未锁版本的包升了小版本。
  - cloud-service `lazycraft/cloud-service:0b1a31c-npu-openai`(`docker-compose.yml`):仍是热修镜像(在 12-16 的环境镜像上只替换 `serve.py`),**原因见下条**。
- **cloud-service 暂不能按现行 Dockerfile 全量构建**:Dockerfile 末尾的 sampler 补丁(`cloud-service/patches/patch_vllm_ascend_sampler.py`,12-17 提交,此前从未进过镜像)会让引擎**每个请求必崩**。全量镜像 `lazycraft/cloud-service:0b1a31c-full` 已构建并试运行,第一个请求即报
  `EZ1001: Tensor k not implemented for DT_INT64, should be in dtype support list [DT_INT32,]`,随即回滚。
  根因:补丁在 `_apply_top_k_top_p` 里把 `k` 强转成 `torch.long`(int64),而 `npu_top_k_top_p` 只接受 int32(原代码里 vLLM 传入的 `k` 就是 int32);Qwen3 的默认采样参数带 `top_k=20`,正好落在这个分支。
  补丁修好之前,cloud-service 只能用热修镜像。全量构建的前提:先拉基础镜像并打上 Dockerfile 里写的 tag
  (`docker pull registry.cn-hangzhou.aliyuncs.com/lazyllm/lazyllm:0b1a31c && docker tag registry.cn-hangzhou.aliyuncs.com/lazyllm/lazyllm:0b1a31c lazycraft/cloud-service-base:0b1a31c`,本机已拉好)。
- **快速热修方式(备用)**:`back/Dockerfile.hotfix`、`cloud-service/Dockerfile.hotfix` 可在原镜像上只叠加源码 / 补丁,几分钟内完成。
- 旧镜像保留为 `*:backup-20261219`。
- **步骤**:更新镜像 → `docker compose up -d` api / worker / beat / web / cloud-service → **`docker exec docker-nginx-1 nginx -s reload`** → 在平台上重启存量推理服务(重建 cloud-service 容器会停掉推理进程,重启后才是 OpenAI 模式)。
- **回滚**:`LAZYLLM_INFER_OPENAI_API=0` 并重启 cloud-service 与推理服务,回到 legacy `/generate`(参数已在镜像内验证);整体回滚用 backup 镜像 tag。
- **存量应用**:打开画布时选择器会把节点里的服务地址刷新为当前地址并回填服务 id;不打开也能正常运行(运行时解析)。

### 16.5 未覆盖与已知限制

1. 昇腾历史崩点(长 prompt、首条推理)只做了常规短请求,未做压力回归。
2. embedding / rerank / VL 服务在新 cloud-service 上的真实部署未验证(本机没有对应模型;只在镜像内验证了参数不再外泄)。
3. 在线模型(SiliconFlow / DashScope)的思考参数、AI 助手三个接口、AI 评估接口:代码已改,未实测。
4. 对外 API「同名最新服务已停止则顺延」只被单测覆盖(现网只有一个服务)。
5. 思考与正文交错输出时,流式展示顺序可能错位(常见的「先思考后回答」形态正常);最终结果不受影响。
6. 流式响应里 `model` 字段是上游的 `lazyllm`(逐块透传不重写),非流式已改回请求的模型名。
7. B2-10(辅助节点剥历史思考)、折叠块计时、D3-8 用量审计仍未做(同 15.7)。
8. 以下是原有行为,本次未处理:删除应用不级联删除工作流记录;思考耗尽 `max_tokens` 时正文为空。
9. **sampler 补丁有缺陷,未修**(见 16.4):现网 cloud-service 因此仍在不含该补丁的环境上运行,补丁要修的「top_k 关闭时打崩引擎」问题在现网依旧存在。

### 16.6 验收数据清理

测试应用、测试 API Key、一条孤儿工作流记录已删除;三个存量应用的调试引擎均为停止态,没有残留调试历史。
