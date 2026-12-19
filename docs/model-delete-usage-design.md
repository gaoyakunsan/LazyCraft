# 模型管理:已下载模型删除 + 使用情况展示 设计文档(v1.2)

> 状态:**一期 + 二期第 1/2 项已上线并真机验收通过(2026-12-19 晚,镜像 `*20261219-model-delete`;API 全链路 + UI 弹窗/角标均验证)**。评估过程与现网实证见 `docs/model-delete-download-plan.md`(v0.2),本文档为其完整设计稿。
> 范围:① 删除已下载/下载失败的本地模型(释放磁盘);② 模型卡片展示"被哪些空间/推理服务使用";③ 删除时联动提示;④(v1.2)普通用户删本地副本;⑤(v1.2)下载中取消下载。
> **实现状态(§13 交付物 → 实际落点)**:后端 `parts/models_hub/delete_service.py`(校验链/聚合/rename-then-rmtree/CLI 恢复)、`controller.py` 三个新接口(`/mh/delete_download[/preview]`、`/mh/cancel_download/<id>`)、`ModelStatus.DELETING=5`、`fields.py infer_usage`、`refer_service.py` 三值守卫、`service.py` 子模型 bug 修 + 下载子进程编排(spawn + Pipe + redis 取消标记)、`download_control.py`(取消标记/子进程 runner)、`appcmd.py mh-delete-cleanup`;前端 `infrastructure/utils/model-usage.ts`、`modelWarehouse.ts` 三个 fetcher、`modelManage/page.tsx`(角标/Popover/删除中/Modal/入口放开)、`processCom.tsx`(取消下载按钮);测试 `tests/module_tests/models_hub/test_model_delete.py`(13 项)、`test_download_cancel.py`(7 项)、`front/__tests__/infrastructure/model-usage.test.ts`(11 项)。
> **v1.1 新增:删除后必须支持重新下载,重新下载后必须支持推理部署(§5.6 全链路验证;§5.3 删除改为"先改名后删"防残缺目录被复用)。**
> 基线决策(推荐项已作为默认设计,§14 列出待拍板项):有引用**拒绝并列名**、简单确认、删除下载=**回到未下载态**(已被"支持重新下载"需求确认为硬性要求)、`lazyllm_model_cache` **一期不动**。

## 1. 背景与问题

模型管理(模型仓库)中,从模型平台(modelscope/huggingface)下载到本地的模型无法有效删除:

1. 现有删除(`/mh/delete`)对下载模型**只软删数据库记录,磁盘文件永不清理**
   (`service.py::delete_model` 中 `shutil.rmtree` 被注释),几十 GB 永久占盘;
2. 删除会**静默停止**引用该模型的推理服务(包括生产服务),无确认、无提示;
3. 引用守卫漏判:`workrefer.target_id` 存模型名,守卫按 `str(model.id)` 查;
4. 有微调子模型时,子模型循环 AMP 调用失败直接 `return False`,整体删除失败且无原因;
5. 普通用户对内置清单的下载产物无删除入口;
6. 卡片上看不到模型被谁使用,用户删除前无法预判影响面。

现网实证(2026-12-19,详见附录 A):`models_hub` 62 行软删 0 行;已下载 9 个占盘
约 120G+;4 条推理服务引用已下载模型(Qwen3-14B ×2、72B-AWQ、bge-m3)。

## 2. 目标与非目标

**目标(一期,管理员视角)**
1. 管理员可删除「已下载 / 下载失败」的本地模型,删除后**磁盘空间释放**;
2. 删除前可见**引用检查结果 + 磁盘占用**,有引用时明确拒绝并列出引用者;
3. 模型卡片展示使用情况(空间数 + 推理服务数,hover 明细);
4. 删除后内置清单行回到「未下载」态,**支持再次下载**(硬性要求);
5. **重新下载后必须支持推理部署**(硬性要求,全链路依赖分析见 §5.6);
6. 操作可审计、可恢复。

**非目标(二期及以后)**
- 普通用户删除内置模型的本地副本;
- 下载中取消下载;
- `lazyllm_model_cache` 缓存副本联动清理;
- 应用草稿 graph JSON 深扫描;
- 卡片上区分服务运行态(需批量查 AMS);
- 删除时自动停服(一期只拒绝)。

## 3. 现状数据模型(与本文相关部分)

### 3.1 表与关系

| 表 | 关键字段 | 说明 |
|----|----------|------|
| `models_hub`(Lazymodel) | `model_type`(local/online)、`model_status`(见 3.2)、`model_path`、`model_from`、`builtin_flag`、`user_id`、`tenant_id`、`parent_model_id`、`deleted_flag`、`model_key`、`download_message` | 模型主表。内置清单行 `builtin_flag=1`、`user_id=管理员`;下载后 `model_path=LAZYLLM_MODEL_PATH/<name>` |
| `infer_model_services` | `id`、`name`、`tenant_id`、`gid`、`model_id`、`model_num_gpus` | 推理服务。**无状态列**,运行态由 AMS(31340)实时查询;`gid` 带空间前缀(如 `00000000-Qwen3-14B`) |
| `tenants` | `id`、`name` | 空间。**存在同名空间**(现网 3 个"个人空间"),展示需消歧 |
| `workrefer`(WorkflowRefer) | `app_id`、`target_type`、`target_id`(字符串) | 工作流引用。模型引用的 `target_id` 实际存**模型名**(如 'qwen-tts'),守卫却按 id 查 → 漏判 |
| 知识库绑定 | `knowledge_base/model.py:90` `model_id`(String) | embedding/rerank(如 bge-m3)可被知识库绑定;实现时定位具体表与字段名 |

### 3.2 模型状态枚举(`ModelStatus`)

| 值 | 枚举 | 含义 | 前端渲染 |
|----|------|------|----------|
| 1 | START | 未下载 | Tag「未下载」 |
| 2 | DOWNLOAD | 下载中 | ProcessCom 进度组件 |
| 3 | SUCCESS | 已下载 | 「已下载」 |
| 4 | FAILED | 下载失败 | 「下载失败」+ hover 信息 |
| **5(新增)** | **DELETING** | **删除中** | Tag「删除中」,按钮全部禁用(本文档新增) |

### 3.3 磁盘布局

- 下载落盘:`LAZYLLM_MODEL_PATH = /mnt/lustre/share_data/models/<model_name>`;
- 下载缓存:`LAZYLLM_MODEL_CACHE_DIR = /mnt/lustre/share_data/lazyllm_model_cache`
  (现网 4.3G,含 bge-m3 副本;**一期不动**);
- 现网已下载模型与占用:Qwen3-32B 62G、Qwen2.5-72B-Instruct-AWQ 39G、
  Qwen2.5-7B-Instruct 15G、bge-m3 4.3G 等,合计 120G+。

## 4. 总体设计

```
卡片(角标"被N空间·M服务使用")        删除按钮
   │ /mh/list 聚合字段 infer_usage        │ 点击
   └──────────┐                          ▼
              │              Popconfirm 升级为 Modal
              │                          │ preview 接口
              ▼                          ▼
      [复用] 引用聚合模块  ◄────  /mh/delete_download/preview
      (services + tenants +              │ allowed?
       workrefer + KB + 子模型)          ▼
                                 /mh/delete_download {confirm}
                                         │ 同步:status=5(删除中)+审计
                                         ▼
                                 后台任务:rename→rmtree(model_path)
                                         │ 成功
                                         ▼
                          内置行:status=1、path 清空(回到未下载)
                          上传行:deleted_flag=1(软删)
```
       ▲                                    │
       └──── 重新下载(缓存秒下) ◄── 下载入口(status=1) ──► 部署推理服务(start_service)

核心语义:**删除内置清单的下载产物 = 移除本地副本**,不是删目录记录——
行保留、`model_status` 回 1、`model_path` 清空,清单里可重新下载,
重新下载后推理部署按模型名重新解析目录即可恢复(§5.6)。
用户上传/自建模型(非内置)走真正的软删分支。

## 5. 后端设计

### 5.1 API(新增,不动存量 `/mh/delete`)

统一入口前缀 `/console/api`,登录态必需(`@login_required`)。响应沿用仓库
`build_response` 风格(`{status, message, result}`),以下只描述 `result`。

**① 引用预览**

```
POST /mh/delete_download/preview
{"model_id": 40}
```

成功 `result`:

```json
{
  "allowed": false,
  "model_name": "Qwen/Qwen3-14B",
  "disk_size": 285212672,
  "disk_size_display": "28.5GB",
  "builtin": true,
  "usage": {
    "service_count": 2,
    "spaces": [
      {"tenant_id": "efb0...", "tenant_name": "民政", "tenant_key": "efb0ed6b"},
      {"tenant_id": "0000...01", "tenant_name": "个人空间", "tenant_key": "00000000-01"}
    ],
    "services": [
      {"id": 4, "name": "Qwen3-14B", "tenant_name": "民政", "tenant_key": "efb0ed6b", "num_gpus": 2},
      {"id": 30001, "name": "Qwen3-14B", "tenant_name": "个人空间", "tenant_key": "00000000-01", "num_gpus": 2}
    ],
    "workflow_refs": [],
    "knowledge_base_refs": [],
    "child_models": []
  },
  "reasons": ["推理服务「民政·Qwen3-14B」(id=4)正引用该模型", "推理服务「个人空间·Qwen3-14B」(id=30001)正引用该模型"]
}
```

- `allowed=true` 当且仅当 `reasons` 为空;
- `tenant_key`:空间消歧标识(规则见 §7.2);
- 模型不存在 / 已删除:`status=400`,message 说明。

**② 执行删除**

```
POST /mh/delete_download
{"model_id": 40, "confirm": true}
```

- `confirm` 必须为 `true`,否则 400;
- 校验链(§5.3)任一失败:`status=400`,`reasons` 原样返回给前端展示;
- 全部通过:同步置 `model_status=5`(DELETING)+ 写审计日志,启动后台删除任务,
  返回 `result: {"message": "删除中"}`;
- 幂等/并发:已是 `model_status=5` 再请求 → 400「该模型正在删除中」。

### 5.2 校验链(顺序执行,任一失败即拒绝并汇总 reasons)

| # | 检查 | 规则 | 失败提示(前端展示) |
|---|------|------|----------------------|
| 1 | 权限 | `current_user.id == Account.get_administrator_id()` | 「仅管理员可删除」 |
| 2 | 对象 | `deleted_flag=0`、`model_type='local'`、`builtin_flag=1`(一期仅内置行) | 「模型不存在」/「仅支持删除已下载的内置模型」 |
| 3 | 状态 | `model_status ∈ {3 SUCCESS, 4 FAILED}`;`model_status=5` → 并发拦截 | 「下载中不可删除」/「正在删除中」 |
| 4 | 推理服务 | `infer_model_services` 中存在 `model_id` 指向它(含子模型 id 集合)的**任意行**(无论运行态)→ 拒绝,逐条列出 `空间名·服务名(id)` | 「需先在推理服务页删除相关服务」 |
| 5 | 工作流引用 | `workrefer` `target_type='model'` 且 `target_id IN (str(id), model_name, model_key)` → 拒绝并列 app | 「被 N 个应用引用」 |
| 6 | 微调子模型 | `models_hub.parent_model_id = model.id AND deleted_flag=0` → 拒绝 | 「存在派生/微调模型,先删除它们」 |
| 7 | 知识库绑定 | KB 子系统模型绑定表(§3.1)按 id 与名字查 → 拒绝并列知识库名 | 「被 N 个知识库引用(embedding/rerank)」 |
| 8 | 路径安全 | `model_path` 非空时:`realpath(model_path)` 必须位于 `realpath(LAZYLLM_MODEL_PATH) + os.sep` 之下;不满足 → 拒绝(防路径穿越/误删共享目录) | 「模型路径异常,禁止删除」 |

> 说明:§5.2-4 之所以"行存在即拒绝"而不看运行态——表里无状态列,运行态查 AMS
> 成本高且易漂移;用户先到推理服务页删掉服务即可解锁。此为基线,§14 决策点 2 可改为
> "已停止的服务行不拦截"。

### 5.3 执行流程

**同步段(请求内)**:
1. 复算磁盘占用(`FileTools.get_dir_path_size(model_path)`),写审计日志
   (`LogService.add(MODEL_MANAGEMENT, DELETE_MODEL, name, path, size)`);
2. `model_status=5`、`download_message=''` 提交;
3. 启动后台任务(沿用 `controller.py` 现有 `async_download_model` 的线程模式)。

**后台任务(先改名后删,rename-then-rmtree)**:
1. `os.rename(model_path, model_path + '.deleting_<ts>')` —— 原子操作,瞬间完成;
   目的是**立即腾出原路径**,防止后续重新下载撞上"目录已存在,直接使用"分支
   复用半删残缺目录(现网下载完成逻辑存在该分支,`service.py` 下载完成处理);
   rename 失败(如目录已不存在)视作"文件已没了",直接跳到第 2 步;
2. **记录重置(不再等 rmtree 完成)**:
   - 内置行:`model_status=1`、`model_path=''`、`download_message=''`;
   - 非内置行(上传/自建,二期放开):`deleted_flag=1`、`Tag.delete_bindings`;
   - 配额返还:`Tenant.restore_used_storage(tenant_id, 同步段实测大小)`;
   → 至此删除对用户已生效,重新下载随时可发起;
3. 后台 `shutil.rmtree(改名后目录)`(尽力而为,失败重试一次);
4. rmtree 仍失败:记录日志告警,残留的 `.deleting_<ts>` 目录由 CLI 兜底清理
   (§12),磁盘暂占直至清理;**模型记录不受影响,重新下载不受阻碍**;
5. AMP 平台删除(远端仓库):保留现有调用、**尽力而为**(异常仅记日志),并修复
   `delete_model` 子模型循环里 `amp_get_model_size` 失败 `return False` 的存量 bug
   (改为记日志继续)。

### 5.4 卡片聚合接口(/mh/list 扩展)

`modelHubListApi` 返回前,对本页 `model_id` 集合做**一次**聚合:

```sql
SELECT s.model_id, s.id, s.name, s.model_num_gpus, s.tenant_id, t.name AS tenant_name
FROM infer_model_services s
LEFT JOIN tenants t ON t.id = s.tenant_id
WHERE s.model_id IN (:page_model_ids)
```

Python 侧按 `model_id` 分组,产出 `infer_usage`(§5.1① 的 `usage` 结构去掉
workflow/KB/子模型三个字段——列表页只算服务维度,全量校验只在 preview 做),
`fields.py` 增加 `model_infer_usage_fields` 并挂到 `model_fields`。
无引用的模型 `infer_usage=null`,响应体积不变。

> 与 preview 的关系:服务维度的聚合逻辑抽成同一个模块函数
> (`collect_infer_usage(model_ids)`),列表与 preview 共用,避免两处口径漂移;
> preview 在此之上叠加工作流/KB/子模型校验。

### 5.5 引用守卫修正(顺带交付,独立提交)

`ReferManager.is_model_refered(model_id)`:解析模型后改为
`target_id IN (str(id), model.model_name, model.model_key)` 三值查询;
存量 `/mh/delete` 直接受益(堵住"应用引用了却删得掉"的洞)。

### 5.6 「删除 → 重新下载 → 推理」全链路验证(硬性需求)

**需求**:删除后要支持再次下载;下载之后要支持推理。逐环节核对代码后的结论:
**本设计的"回到未下载态"语义天然满足,无需改动下载与推理链路**,依赖闭环如下。

**(a) 重新下载链路(复用现有入口,零改动)**

| 环节 | 现有代码行为 | 删除后的状态是否满足 |
|------|--------------|----------------------|
| 触发入口 | 卡片下载按钮 / `/mh/retry_download/<id>`(`builtin_flag` 行放行,要求 `model.can_download`,即 hf/ms 来源) | 行未删、`model_key`/`model_from`/`access_tokens` 原样保留 → 可触发 |
| `download_model` 开始 | 置 `status=2(下载中)`、`model_path=model_key` | status=1 → 正常进入 |
| 下载本体 | lazyllm `ModelManager.download(model_key)`;**缓存命中则免网络**(本地 `lazyllm_model_cache` 残留副本反而使重下秒完成) | 一期不动缓存 → 重下快 |
| 下载完成 | 复制到 `LAZYLLM_MODEL_PATH/<model_name>`(rename-then-rmtree 已腾出原路径,不会撞"目录已存在直接使用"分支)→ `model_path` 落回真实路径、`status=3` | 路径恢复原值 |

**(b) 推理链路(复用现有部署,零改动)**

| 环节 | 现有代码行为 | 依赖的字段/文件 | 删除影响 |
|------|--------------|------------------|----------|
| 建服务/启动 | `start_service`:`Lazymodel.query.get(service.model_id)` → 取 `model_name` → `ams_start_service(空间前缀键, model_name, gpus)` | 仅 `model_id`(行存在)与 `model_name` | 行保留 → 正常 |
| AMS 侧解析 | cloud-service 按 `LAZYLLM_MODEL_PATH/<model_name>` 找模型目录启动 vLLM | 磁盘文件 | 已由重下恢复 → 正常 |
| 微调产物特例 | `model_from='finetune'` 时用 `model_key_ams:model_name` | `model_key_ams` | 删除只清 `model_path`,**不动** `model_key`/`model_key_ams` → 不受影响 |

**(c) 引用一致性**

- 校验链保证删除时**无任何推理服务行/工作流引用/知识库绑定**存在(§5.2-4~7),
  所以删除→重下期间不存在悬挂引用;
- 重下后 `model_id` 不变,再次创建推理服务、应用重新绑定模型均按原 id 工作。

**(d) 状态机(全周期)**

```
1 未下载 ──下载──► 2 下载中 ──成功──► 3 已下载 ──删除──► 5 删除中 ──改名+重置──► 1 未下载
   ▲                    │失败                                 (文件后台清理)
   │                    ▼
   └────重试下载──── 4 下载失败 ──删除──► 1 未下载(同上)
   
3 已下载 ──部署──► 推理服务(Ready)──请求──► 正常推理
```

> 结论:**重新下载与推理能力是"回到未下载态"语义的直接推论**——
> 这也反向确认了 §14 决策点 1 不能选"真正软删行"(软删后清单行消失,
> 重下需要重建清单与 id,服务与应用的历史绑定全部失效)。

### 5.7 (v1.2) 普通用户删本地副本 + 下载中取消下载

**① 普通用户删本地副本**:删除两接口去掉管理员校验(登录即可),前端删除入口
对内置已下载/失败模型放开到所有用户(`canDeleteDownload`)。依据:下载产物是
全局共享副本,「能下载即能删」与现有下载权限模型对称;被引用时校验链拒绝,
不会伤及他人使用中的资源。

**② 下载中取消下载**:lazyllm 下载器的进度 callback 跑在独立轮询线程且异常被吞,
无法据其中断——因此把下载本体放进 **spawn 子进程**(`download_control.run_download_child`),
进度经 multiprocessing Pipe 回传主进程再推 websocket;「取消」= 主进程轮询到
redis 取消标记后 `terminate()` 子进程(SIGTERM),模型回到「未下载」态
(`download_message='下载已取消'`),缓存分片下次下载可续用。

- 新接口:`POST /mh/cancel_download/<model_id>`(登录即可,status=2 才可取消);
- 取消标记:redis `model_download_cancel:{id}`,TTL 24h,下载收尾清理;
  redis 不可用时降级(读失败按未取消、写失败返回错误提示);
- 子进程异常退出/管道断裂均有兜底(按"下载进程异常退出"走失败分支);
- `ProcessCom` 组件加「✕ 取消下载」按钮,取消后经 websocket is_end 或列表刷新同步卡片。


## 6. 数据变更

- **无表结构迁移**。新增枚举值 `ModelStatus.DELETING = 5`;
- 兼容性:旧前端遇到 `model_status=5` 会渲染成"无状态 Tag"(现有代码仅匹配
  1/2/3/4),不影响功能;**前后端同版本发布**即可。

## 7. 前端设计

### 7.1 位置与组件

- 页面:`modelWarehouse/modelManage/page.tsx` 卡片(现有 Row/Col 循环);
- API 封装:`infrastructure/api/modelWarehouse.ts` 新增
  `deleteDownloadPreview` / `deleteDownload`;
- 状态渲染:卡片状态区新增 `model_status==5` → Tag「删除中」(色同下载中),
  卡片上「下载/删除」操作禁用。

### 7.2 卡片使用情况角标

- 显示条件:`model_type='local' && model_status==3 && infer_usage?.service_count > 0`;
- 形态:状态 Tag 下加一行小字「被 2 个空间 · 2 个推理服务使用」,hover `Popover`
  列明细,每行:`{tenant_name}({tenant_key}) · {service_name} · 占{num_gpus}卡`;
- **消歧规则**:`tenant_key` 生成——`tenant_id` 形如 `00000000-0000-0000-0000-000000000001`
  (个人空间)时取短形如 `00000000-01`;普通 uuid 取前 8 位(如 `efb0ed6b`);
  仅当本页存在**同名空间**时才在 UI 上展示括号消歧段,否则只显示名字;
- 无引用不渲染,保持卡面干净。

### 7.3 删除确认 Modal(替换现有 Popconfirm)

状态机:

```
点击删除 → Modal(open, loading, 调 preview)
  ├─ preview 失败(网络/400)      → 展示错误,仅「关闭」
  ├─ allowed=false                → 列出 reasons(逐条) + 「知道了」
  └─ allowed=true                 → 展示:「将永久删除本地文件,预计释放 {disk_size_display};
                                     内置清单将回到未下载态,可重新下载」
                                    + 「取消 / 确认删除」(简单确认,基线)
                                        │ 确认 → delete_download
                                        │        ├─ 成功 → Toast「删除中」→ 刷新列表(卡片变「删除中」)
                                        │        └─ 400  → Toast 展示 reasons
```

- 有引用时 Modal 中直接列出 `usage` 明细(与卡片 Popover 同源);
- 轮询:一期不做(卡片手动刷新可见状态);「删除中」卡片在下次列表刷新自然消失
  或回到「未下载」。

## 8. 边界与异常场景

| 场景 | 行为 |
|------|------|
| 删除中再点删除 / 调接口 | 400「正在删除中」 |
| 下载中(status=2)点删除 | 400「下载中不可删除」(取消下载是二期) |
| `model_path` 为空 / 磁盘目录已不存在 | 跳过改名/rmtree,只做记录重置(回未下载态),正常成功 |
| 目录被手动移走/改名 | `realpath` 校验失败 → 400「模型路径异常」;管理员确认后可手动清记录(CLI) |
| rename 成功但 rmtree 失败(权限/占用) | 记录已重置不受影响,重下不受阻碍;残留 `.deleting_<ts>` 目录告警 + CLI 清理 |
| 删除后立刻重新下载 | 原路径已腾出 → 走完整复制;lazyllm 缓存命中则免网络秒下 |
| 重新下载后立即部署推理 | AMS 按模型名解析目录,文件已恢复 → 正常(§5.6) |
| 重下时 lazyllm 缓存损坏(罕见) | 下载失败 status=4,现有失败链路自愈(重试/删后重下) |
| 多人同时看卡片 | 聚合为只读查询,无一致性问题;删除后他人列表刷新即见 |
| 同名空间 | 卡片/弹窗按 §7.2 消歧 |
| 模型是生产服务在用(如 Qwen3-14B) | 被 §5.2-4 拒绝并列出服务——**这是期望行为** |
| `/mh/delete` 旧接口 | 保留不动(在线模型删除继续用);本地下载模型前端入口全部切新接口 |

## 9. 权限与安全

- 三个新接口均 `@login_required`;删除两接口**登录用户即可**(v1.2,二期第 1 项:
  内置清单的下载产物是全局共享副本,能下载即能删,引用安全由校验链保证——
  被推理服务/工作流/知识库引用时一律拒绝,不会影响他人使用中资源);
- 磁盘删除限定 `LAZYLLM_MODEL_PATH` 子树内(realpath 校验,防符号链接/`..` 穿越);
- 删除不可逆,审计日志记录操作人、模型、路径、大小;
- 跨空间信息可见性:卡片角标(§7.2)对所有用户展示引用明细——引用的是全局
  共享副本,删除影响面本就是全平台的,明细随删除入口一并放开(v1.2)。

## 10. 测试计划

**后端单测(pytest,沿用镜像内跑法)**——校验链逐分支:
1. 非管理员 → 400;非内置行 → 400(一期);
2. status=2/5 → 400;status=4(下载失败)→ 允许;
3. 服务引用 / 工作流引用(id 与 name 两形态)/ 子模型 / KB 绑定 → 各自拒绝且 reasons 正确;
4. 路径穿越(`model_path=/mnt/lustre/../../etc`)→ 400;路径为空 → 跳过磁盘步骤成功;
5. 后台删除成功 → status=1、path 清空;rmtree 抛错 → 状态回退 + message;
6. `collect_infer_usage` 聚合正确性(多空间、同名空间、无引用);
7. workrefer 三值守卫修正的回归。

**前端 jest**:Modal 三态(失败/拒绝/可删)渲染快照;角标显隐条件;消歧展示逻辑。

**真机验收**(现网昇腾机,按 §4 流程):
1. **全链路主用例(对应硬性需求)**:下载一个小模型(如 bge-large-zh-v1.5)→
   删除(preview allowed → 确认 → 「删除中」→ 回「未下载」)→ **再次下载** →
   **部署推理服务到 Ready → 跑通一次推理请求**;`df -h` 确认两次磁盘变化
   (删除释放、重下回升);
2. 删 Qwen3-14B:拒绝并列出「民政·Qwen3-14B(id=4)」「个人空间·Qwen3-14B(id=30001)」;
3. 删 bge-m3:拒绝并列出「个人空间·bge-m3(id=60001)」;
4. 卡片角标:Qwen3-14B 显示「被 2 个空间 · 2 个推理服务使用」,hover 明细正确、同名空间有消歧;
5. 删除进行中刷新列表:状态「删除中」,按钮禁用;
6. 删除下载失败(status=4)的模型:同样回到「未下载」,重下走全量;
7. 人工制造 rmtree 失败(如 chattr +i 某文件):记录正常重置、`.deleting_*` 残留被
   CLI 清理,重下不受阻碍。

## 11. 分期与工作量

| 阶段 | 内容 | 估算 |
|------|------|------|
| 一期 | §5-§9 全部(管理员 + 内置行 + 卡片角标 + Modal + 两个 bug 修:子模型 return False、workrefer 守卫) | 后端 2 人日、前端 1 人日 |
| 验收 | 单测 + 真机验收 | 1 人日 |
| **一期合计** | | **4 人日** |
| 二期 | ~~普通用户删本地副本~~、~~下载取消~~(**v1.2 已实现**,见 §5.7)、`lazyllm_model_cache` 联动清理、graph 深扫描、卡片运行态展示(查 AMS)、「已停止服务行不拦截」 | 前两项已交付;其余另评估 |

## 12. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 误删生产模型 | 服务引用强制拦截(基线)+ 简单确认弹窗展示释放大小;审计可追溯 |
| rmtree 误删共享目录 | realpath 限定 `LAZYLLM_MODEL_PATH` 子树 |
| 内置行回退状态与缓存不一致(重新下载很快,因文件缓存) | 一期不动 `lazyllm_model_cache`,行为可预期 |
| 旧前端 + 新后端兼容 | status=5 旧前端显示空白 Tag,无功能损坏;前后端同发 |
| 后台任务线程崩溃(容器重启) | status=5 残留 → CLI 兜底,**按磁盘实况判定回退值**:`LAZYLLM_MODEL_PATH/<模型名>` 目录仍在(线程死于 rename 前)→ 回 3 并恢复 `model_path`;目录不在(已改名 `.deleting_*`,删除已生效)→ 回 1 清 path(随 §5.4 CLI 交付) |

## 13. 交付物清单(一期)

1. 后端:`/mh/delete_download(/preview)`、校验链模块、`collect_infer_usage` 共用模块、
   后台删除任务(rename-then-rmtree)、`ModelStatus.DELETING`、`/mh/list` 的
   `infer_usage` 字段、子模型 `return False` bug 修、`ReferManager` 三值守卫、
   CLI 兜底命令(清理 `.deleting_*` 残留目录、将残留的 status=5 行回退);
2. 前端:卡片角标 + Popover、「删除中」状态、删除 Modal、API 封装;
3. 测试:pytest 用例、jest 用例、真机验收记录;
4. 文档:本文档更新实现状态,交接记录补条目。

## 14. 决策点记录

| # | 决策 | 基线(已按此设计并实现) | 备选 | 状态 |
|---|------|--------------------|------|------|
| 1 | 删除语义 | 内置行回到「未下载」态 | 真正软删行(清单需重建) | **已确认**(用户硬性要求:删除后须可重下、重下后须可推理,见 §5.6;软删行方案与该需求冲突,排除) |
| 2 | 服务引用时 | 一律拒绝并列名(行存在即拦) | 已停止的行放行 / 确认后自动停服并删行 | **按基线实现**(可后调) |
| 3 | 确认强度 | 简单确认 + 展示释放大小 | 输入模型名确认 | **按基线实现**(可后调) |
| 4 | `lazyllm_model_cache` | 一期不动(重下反而受益于缓存) | 联动清理 | **按基线实现**(可后调) |
| 5 | 一期范围 | 仅管理员 + 仅内置行 | 放开上传模型删除 | **按基线实现**(可后调) |

## 附录 A:现网实证快照(2026-12-19)

- `models_hub` 62 行(online 26 + local 内置 36),`deleted_flag=1` 共 0 行;
- 已下载(model_status=3)9 个;微调子模型(parent_model_id>0)0 个;
- 引用已下载模型的推理服务 4 条:
  - id=4 「民政」 Qwen3-14B;id=30001 「个人空间」 Qwen3-14B(gid=00000000-Qwen3-14B,生产);
  - id=30002 「民政」 Qwen2.5-72B-Instruct-AWQ(服务名 "aaa");
  - id=60001 「个人空间」 bge-m3(gid=00000000-bge-m3);
- `workrefer` 10 行,模型引用的 target_id 均为模型名('glm-asr'、'qwen-tts');
- 空间(tenants)6 个,其中 3 个同名「个人空间」;
- 磁盘:models 目录 ~460G(含非平台下载的存量目录);
  `lazyllm_model_cache` 4.3G。
