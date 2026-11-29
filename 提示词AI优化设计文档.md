# 设计文档：提示词 AI 优化功能

> 版本：v0.3（已实现）
> 日期：2026-11-28 设计，2026-11-29 实现
> 范围：
> 1. 应用商店「大模型节点（OnlineLLM）」「图文理解节点（VQA）」的提示词编辑区；
> 2. 提示词库新建/编辑弹窗的「系统角色 / 用户角色」输入区（v0.2 新增）。
> 能力形式：前端通用可复用组件 + 后端通用接口。

---

## 1. 背景与目标

工作流编排时，「大模型节点」和「图文理解节点」的提示词（**系统角色指令 / 用户输入模板**）完全靠手写，质量依赖用户经验。目标：

- 在这两个节点的两个提示词输入区增加 **「AI 优化」** 按钮；
- 由平台调用一个 **系统模型**（平台级配置）对当前提示词做改写优化；
- 流式返回优化结果，用户**预览确认后才回填**，不直接覆盖原内容。

## 2. 已确认的产品决策

| 决策点 | 结论 |
|---|---|
| 系统模型配置方式 | **平台级全局配置**（复用现有租户级 AITools 机制，配置一次全局生效） |
| 交互形式 | **优化预览 + 确认采纳**（不直接覆盖） |
| 返回方式 | **流式输出**（SSE） |
| 功能定位 | **通用能力**（组件/接口不绑定具体节点，后续可接入提示词库等） |

## 3. 现状调研摘要（可复用资产）

| 资产 | 位置 | 复用方式 |
|---|---|---|
| 系统模型机制 AITools | 后端 `back/src/parts/models_hub/model.py:580`（表 `ai_tools`，字段 name/inferservice/model_name/tenant_id）；配置接口 `parts/workspace/members.py:920`（`POST /workspaces/ai-tool/set`，超管） | **新增一条能力项「提示词智能优化」**，走同一套配置/读取机制 |
| AI 能力配置 UI | 前端 `front/app/(anotherLayout)/user/group/pageAiModel.tsx`（内置「Prompt智能生成」「代码智能生成」两条能力，:31-45） | 内置列表加一行「提示词智能优化」 |
| 模型解析 + LLM 调用范式 | 后端 `parts/app/workflow_api.py:796` `AIPromptAssistant`（AITools 按名查询 → local/online 分支 → `lazyllm.TrainableModule` / `OnlineChatModule`） | 照抄其模型解析骨架 |
| SSE 流式范式 | 后端 `workflow_api.py:288` `NodeRunStreamApi`（`Response(stream_with_context(...), mimetype="text/event-stream")`）；前端 `front/infrastructure/api/base.ts:534` `ssePost`（支持 onData/onError/AbortController 中断） | 新接口按此实现 |
| 提示词编辑器 | 前端 `front/app/components/taskStream/elements/_foundation/components/form/field-item/prompt-editor/modules/setup-query/index.tsx:336-386`（dict 分支，「系统角色指令」:341、「用户输入模板」:364）；输入组件 `pro-query-entry.tsx`（Lexical） | 按钮插入点；**OnlineLLM 与 VQA 共用此组件，改一处覆盖两个节点** |
| 提示词存储格式 | graph JSON 中两节点的 `payload__prompt` 均为 `{"system": "...", "user": "..."}` dict（已验证内置应用「多模态问答助理测试.json」的 VQA 节点） | 优化目标即该 dict 的 system/user 值 |
| AI 弹窗先例 | `code-ai-modal.tsx`（节点内 AI 生成代码，AbortController + loading）、`front/app/components/AIPromptModal/index.tsx`（提示词库 AI 生成，含会话） | 参考交互与实现 |
| AI 按钮门控 | `front/shared/hooks/permit-context.tsx` `usePermitContext().statusAi` | 按钮显隐沿用 |

**存储/保存**：节点编辑为纯前端 zustand 修改，经 `handleNodeDataUpdateWithSyncDraft` → `POST /apps/{appId}/workflows/draft` 整图保存。本功能**不新增任何数据库表**，优化动作本身不落库。

## 4. 总体方案

```
┌─ 节点编辑面板（OnlineLLM / VQA 共用）──────────────────┐
│  系统角色指令 [✨AI优化]                                │
│  ┌──────────────────────────────┐                     │
│  │ Lexical 编辑器               │                     │
│  └──────────────────────────────┘                     │
│  用户输入模板 [✨AI优化]                                │
└───────────────────────────────────────────────────────┘
        │ 点击「AI优化」
        ▼
┌─ PromptOptimizeModal（通用组件，预览+确认）─────────────┐
│  当前提示词(只读摘要) / 优化要求(可选输入)               │
│  优化结果区 ← SSE 流式逐字渲染                          │
│  [重新生成] [取消]  →  [采纳](回填编辑器) / [放弃]       │
└───────────────────────────────────────────────────────┘
        │ ssePost → POST /console/api/apps/workflows/prompt_optimize/stream
        ▼
┌─ 后端 AIPromptOptimizeApi ────────────────────────────┐
│ 1. check_can_write()                                   │
│ 2. 读 AITools「提示词智能优化」→ 未配置返回特定错误码     │
│ 3. 解析模型(inferservice local/online 分支,            │
│    复用 AIPromptAssistant 骨架)                         │
│ 4. 按优化目标加载元提示词(system/user 两套)              │
│ 5. lazyllm stream=True 生成 → SSE 逐块下发              │
└───────────────────────────────────────────────────────┘
```

## 5. 详细设计

### 5.1 系统模型配置（平台级）

复用 AITools 机制，**新增能力项 `name = "提示词智能优化"`**：

- **后端**：无需改表。`AIToolSetApi`（`/workspaces/ai-tool/set`）是全删重插模式，天然支持新条目；配置结构沿用 `{name, inferservice, model_name}`（inferservice=local 或在线）。
- **前端**：`pageAiModel.tsx` 内置能力数组（:31-45）追加 `{ name: '提示词智能优化', desc: '用于节点提示词 AI 优化功能' }`，UI 与保存逻辑零改动。
- **读取**：新接口中按
  `AITools.query.filter(tenant_id == current_user.current_tenant_id, name.like("%提示词智能优化%")).first()`
  查询；未查询到 → 返回结构化错误（见 5.2 错误码）。
- **为什么不复用「Prompt智能生成」**：该能力语义是"从一句需求从零生成提示词"（带意图过滤），与本功能"改写优化已有提示词"的目标、元提示词、入参都不同，独立条目可分别配置不同档位的模型。

### 5.2 后端 API

新增 `AIPromptOptimizeApi(Resource)`，注册于 `parts/app/workflow_api.py` 尾部（与 AIPromptAssistant 同文件同风格）。

**接口**

```
POST /console/api/apps/workflows/prompt_optimize/stream
Content-Type: application/json
Response: text/event-stream (SSE)
权限: check_can_write()   （与 AIPromptAssistant 一致）
```

**请求体**

```jsonc
{
  "prompt": "待优化的提示词原文",
  "prompt_type": "system | user",        // 优化目标，决定元提示词
  "node_kind": "OnlineLLM | VQA",        // 仅作上下文提示，接口本身不绑定节点（通用性）
  "instruction": "用户的附加优化要求，可为空", // 如「更简洁」「增加输出 JSON 的要求」
  "variables": ["var1", "var2"]          // 编辑器当前引用的变量名，用于约束保留（可选）
}
```

**SSE 事件**（沿用前端 `ssePost` 已支持的数据格式）

```
event: message   data: {"chunk": "部分文本"}        ← 逐块输出，多次
event: result    data: {"prompt": "完整优化结果"}    ← 流结束时发一次（前端以此回填，避免拼接误差）
event: error     data: {"code": "...", "message": "..."}  ← 失败时
```

**错误码约定**

| code | 场景 | 前端行为 |
|---|---|---|
| `system_model_not_set` | 租户未配置「提示词智能优化」模型 | 弹窗内引导：管理员跳转 AI 能力配置页，普通用户提示联系管理员 |
| `model_call_failed` | 模型调用异常/超时 | Toast 提示，可重试 |
| `prompt_empty` | prompt 为空 | 前端直接拦截（按钮 disabled），接口兜底 |
| `prompt_too_long` | 超过上限（建议 8000 字符） | Toast 提示 |

**模型调用**（照抄 AIPromptAssistant 骨架，加流式）：

- `inferservice.lower() == "local"` → `lazyllm.TrainableModule(model_name.split(":", 1)[0]).start()`，流式经 `lazyllm.FileSystemQueue()` 轮询取增量（同 `engine_executor.py` 模式）；
- 在线 → `LazymodelOnlineModels.query.filter_by(model_key=model_name)` + `ModelService.get_model_apikey_by_id` → `lazyllm.OnlineChatModule(model=..., source=..., api_key=..., secret_key=..., stream=True)`，调用返回生成器，逐块 yield 成 SSE。

### 5.3 元提示词设计（核心）

后端内置两套元提示词模板（首期放 `parts/prompt/` 下新文件，如 `optimize_prompt.py`，便于后续调优）：

**system（优化系统角色指令）**——优化目标：角色定义清晰、职责边界明确、输出格式与约束完整、无冗余对抗表述；**保持原意不发散**，不得引入原提示词未暗示的业务规则。

**user（优化用户输入模板）**——额外硬性约束：

- **原样保留所有变量占位符**（`{变量名}`），不得增删改名；
- VQA 场景保留对图片输入的引用语义（"图片/图像/上传内容"等指代）；
- 优化方向：指令具体化、消除歧义、明确输出要求，模板结构化（背景→任务→要求→输出格式）。

**构造实际发给模型的 messages**：`[system: 元提示词, user: 待优化原文 + 变量列表 + 附加要求]`。结果只输出优化后的提示词正文，不输出解释（解释放在另一个可选字段 `explanation` 由模型一并返回，前端折叠展示）。

**前端变量校验兜底**：采纳前对比原文与结果的 `{变量}` 集合，不一致时黄条警告「优化结果缺失/新增了变量 x」，允许用户选择仍采纳或放弃（软校验，防止模型幻觉改占位符）。

### 5.4 前端通用组件

新建（不改动现有 AIPromptModal，避免影响提示词库页）：

```
front/app/components/prompt-optimize/
  ├── index.tsx          # PromptOptimizeModal：主弹窗
  └── optimize-button.tsx # PromptOptimizeButton：标题行小按钮（icon-AIshengcheng1，同款风格）
```

**API 封装**：`front/infrastructure/api/prompt.ts` 新增

```ts
createPromptOptimizeStream(...)  // 基于 ssePost，返回 { abort, onData, onError, onFinish }
```

**交互流（预览 + 确认）**：

1. 点击按钮 → 打开 Modal，自动发起 SSE 请求，结果区逐字渲染（显示 loading 光标动画）；
2. 进行中：**[停止]**（AbortController）、**[重新生成]**；
3. 完成后：结果区变为可编辑文本域（用户可手动微调），底部 **[采纳]** / **[放弃]**；
4. 采纳 → 通过现有编辑器 `onChange` 回填 Lexical 编辑器 → 走既有 `handleNodeDataUpdateWithSyncDraft` 保存链路，**无新增保存逻辑**；放弃 → 直接关闭，原文不动；
5. 全程 `statusAi` 门控按钮显隐（`usePermitContext()`），与 code.tsx:57 同款。

**未配置模型引导**：收到 `system_model_not_set` 错误时，Modal 内展示引导卡片——管理员给「前往配置」链接（`/user/group` 页的 AI 能力配置入口），非管理员显示「请联系管理员在工作空间 AI 能力中配置提示词智能优化模型」。

### 5.5 接入点（一处改两节点）

`setup-query/index.tsx` dict 分支（:336-386）：

- 「系统角色指令」标题行（:341）右侧加 `<PromptOptimizeButton promptType="system" />`；
- 「用户输入模板」标题行（:364）右侧加 `<PromptOptimizeButton promptType="user" />`；
- 组件内部从 `dictValue.system` / `dictValue.user` 取当前值，`onChange` 回写对应 key。

由于 OnlineLLM 与 VQA 共用 `ConfigPrompt`，**此一处改动即覆盖两个节点**；`node_kind` 由 `nodeData.payload__kind` 透传（仅作元提示词上下文）。按钮同时出现在两处会不会与 `pro-query-entry.tsx:68-90` 头部的复制/删除按钮冲突——不冲突，标题行与卡片头部是两个区域，首期放标题行（视觉更轻）。

### 5.6 接入点二：提示词库新建/编辑弹窗（v0.2 新增）

位置：`front/app/(appLayout)/prompt/page.tsx` 的新建/编辑 Modal：

- **系统角色**（`name="system"` 的 TextArea，:444-468）：加「AI 优化」入口；
- **用户角色**（`name="user"` 的 TextArea，:469-487）：加「AI 优化」入口。

**与现有 AI 生成按钮的关系**：系统角色已有一个 AI 按钮（icon-AIshengcheng1，:455-471，`statusAi` 门控，打开现有 `AIPromptModal` 做从零生成，结果经 `handleAIConfirm` 回填）。两者并存、语义不同：

| 按钮 | 语义 | 打开 | 结果回填 |
|---|---|---|---|
| AI 生成（已有） | 从零生成，不需要原文 | AIPromptModal（含会话） | 回填到 system 字段 |
| **AI 优化（新增）** | 改写优化当前内容，需要原文 | 新的 PromptOptimizeModal | 回填到各自字段 |

- 系统角色：保留原生成按钮，新增优化入口（按钮 hover 提示区分「AI 生成 / AI 优化」）；
- 用户角色：原来没有任何 AI 入口，新增优化入口（是否也给生成入口待定，首期只加优化）；
- 提示词库是纯 `Input.TextArea`（非 Lexical），回填更简单——直接 `form.setFieldsValue({ system/user: 优化结果 })` + 受控 state 同步；
- 请求参数：`prompt_type` 同样传 `system | user`；`node_kind` 传 `"Prompt"`（新枚举值，仅作元提示词上下文：告知模型这是独立提示词，不是工作流节点内的模板）；`variables` 传空（提示词库无变量注入机制）。

**通用性验证**：本接入点不需要改任何后端代码——这正是 5.2 接口不绑定节点的意义，两个接入点（工作流节点、提示词库）共用同一个接口、同一个弹窗组件。

## 6. 边界与异常

| 场景 | 处理 |
|---|---|
| 原提示词为空 | 按钮 disabled（对空提示词只能"生成"不能"优化"，语义不符） |
| 未开启租户 AI 能力（enable_ai=false） | `statusAi=false`，按钮不显示 |
| SSE 中断/网络失败 | onError → Modal 内显示重试按钮；已收到的部分内容保留在结果区 |
| 用户连续点重新生成 | abort 上一次请求再发起新请求 |
| 模型输出包含解释性文字/Markdown 包裹 | 元提示词强制只输出正文 + 后端对结果做轻量清洗（剥离代码围栏） |
| 超时 | 后端生成侧 120s 超时发 error 事件；前端 fetch 层沿用 5 分钟 customTimeout |

## 7. 预估改动清单

| 端 | 文件 | 改动 |
|---|---|---|
| 后端 | `parts/app/workflow_api.py` | 新增 `AIPromptOptimizeApi` + 路由（~150 行） |
| 后端 | `parts/prompt/optimize_prompt.py`（新建） | 两套元提示词模板 |
| 前端 | `front/app/components/prompt-optimize/`（新建） | 通用按钮 + 弹窗组件 |
| 前端 | `front/infrastructure/api/prompt.ts` | 新增流式调用封装 |
| 前端 | `front/app/components/taskStream/.../prompt-editor/modules/setup-query/index.tsx` | 两处标题行插入按钮 + 回填逻辑 |
| 前端 | `front/app/(appLayout)/prompt/page.tsx` | 系统角色/用户角色两个 TextArea 加优化入口 + 回填逻辑 |

无数据库迁移、无新增依赖。

## 8. 测试要点

1. OnlineLLM / VQA 两节点 × system/user 两目标 = 4 种组合的优化与回填；
2. 含 `{变量}` 的模板优化后变量逐一保留（软校验警告路径）；
3. 提示词库新建/编辑：系统角色、用户角色各自的优化与回填（含编辑既有提示词后再优化的场景）；与系统角色现有「AI 生成」按钮并存不互相干扰；`isView` 查看态下按钮置灰；
4. 未配置系统模型 → 引导文案；配置 local 与 online 两种模型各跑通流式；
5. 中断（停止按钮、断网）、重新生成、采纳/放弃；
6. 权限：无 write 权限用户调接口被拒；`enable_ai=false` 时按钮隐藏；
7. 回归：提示词库页 AIPromptModal（生成功能）不受影响；节点草稿保存链路不受影响。

## 9. 待确认问题

1. **能力命名**：「提示词智能优化」这个 AITools 能力名是否 OK？（会影响配置页展示与后端 like 查询）
2. **优化结果是否需要"解释"折叠区**（模型顺带说明改了什么）？首期建议加，成本低。
3. **是否记录优化历史**（本期方案：不落库，关闭即丢）。若要回溯，后续可加轻量日志表。
4. `prompt_too_long` 上限 8000 字符是否符合实际业务的最大提示词规模？
