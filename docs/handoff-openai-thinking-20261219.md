# 交接记录:思考开关 + 对外 OpenAI 兼容 API(2026-12-19)

> 给接手的人 / 模型。读完这份就能继续,不需要回溯之前的对话。
> 设计与验收的详细记录在 `docs/openai-format-and-thinking-control-plan.md`(v1.4,十六节为准)。
> 分支:`api`,**所有改动都未提交**。

## 1. 任务是什么

需求:工作流调用平台推理服务(Qwen3-14B)时输出总带 `<think>`,无法控制。方案是三件事:

1. 推理服务从 vLLM legacy `/generate` 切到 OpenAI server,这样才有 `chat_template_kwargs` 的传参通道;
2. 前端设置弹窗加「关闭思考过程输出」开关,思考内容在界面上折叠展示;
3. 推理服务 Ready 后,对外提供标准 OpenAI 兼容 API(`POST /openai/v1/chat/completions`)。

首个实现由另一个模型完成,我做了代码评审、修复、在部署机上原地升级并验收。

## 2. 现网状态(截至 2026-12-19 17:45)

这台机器就是部署机(昇腾 910B4 ×6),docker 栈直接跑在上面。

| 组件 | 镜像 | 说明 |
|------|------|------|
| api / worker / beat | `lazycraft/lazycraft-back:openai-20261219-full` | 按正式 Dockerfile 全量构建 |
| web | `lazycraft/lazycraft-front:openai-20261219-full` | 按正式 Dockerfile 全量构建 |
| cloud-service | `lazycraft/cloud-service:0b1a31c-full` | 全量镜像(含**修复后**的 sampler 补丁),2026-12-19 晚切换并真机验证,见 5.1 |
| Qwen3-14B 推理服务 | Ready,OpenAI 模式 | 端口每次重启都会变,实时查 AMS |

- 配置位置:`docker/.env`(`BACK_IMAGE` / `FRONT_IMAGE`)、`docker/docker-compose.yml`(cloud-service 的 image 和环境变量 `LAZYLLM_INFER_OPENAI_API`)。
- 入口:`http://127.0.0.1:30382`(nginx)。
- 回滚镜像都还在:`lazycraft/*:backup-20261219`;cloud-service 还可回 `0b1a31c-npu-openai`(热修镜像,不含 sampler 补丁)。整体回滚 = 改回 tag 后 `docker compose up -d`(compose 里 cloud-service 行已留回滚注释)。
- 关闭 OpenAI 模式:`LAZYLLM_INFER_OPENAI_API=0` + 重启 cloud-service 和推理服务。
- 磁盘占用 158G(本次开始时 102G)。可删的:`lazycraft/cloud-service:0b1a31c-full`(未启用,64GB)和 `lazycraft/cloud-service-base:0b1a31c`(35GB,全量重建 cloud-service 时要用)。

## 3. 已完成并验证过的

代码改动(相对 `main`,全部未提交):

**后端**
- `cloud-service/patches/patch_vllm_ascend_sampler.py`:sampler 补丁 int64→int32 修复(2026-12-19 晚,经用户同意后修改),详见 5.1。
- `cloud-service/lazyllm/tools/infer_service/serve.py`:解析到 vLLM 才切 OpenAI 模式、按模型选 `--reasoning-parser`;vLLM 专用启动参数不再传给 embedding / VL 部署器。
- `back/patches/patch_lazyllm_openai_thinking.py` + `back/Dockerfile`:LazyLLM 构建期补丁(URL 归一化、legacy 路径丢弃 `chat_template_kwargs`、OpenAI 路径上报 token 用量)。
- `back/src/parts/app/node_run/node_infer.py`、`engine_executor.py`:运行时按服务身份解析地址;每次运行前校验地址,服务重启(端口漂移)后自动重建引擎;think 队列处理与清理。
- `back/src/parts/app/node_run/thinking_adapter.py`、`models_hub/model_list.py`:三态开关到请求参数的映射、模型思考元数据。
- `back/src/parts/inferservice/openai_api.py`、`urls.py`:对外 OpenAI 兼容 API 与「API 调用」面板数据源。
- `back/src/parts/app/workflow_api.py`、`evalution/service.py`:AI 助手 / 提示词优化 / AI 评估器关闭思考。
- 测试:`back/src/tests/module_tests/test_thinking_control.py`、`app/test_engine_service_refresh.py`。

**前端**
- `markdown-renderer/think-block.tsx` + `index.tsx`:思考折叠块;含 `<think` 的输出在画布运行面板走 Markdown 渲染(`driveFlow/multi-panel.tsx`、`result-panel.tsx`、`any-type-preview`)。
- `field-item/components/model-settings-modal.tsx`、`inference-service-select.tsx`、`online-model-picker.tsx`:思考开关、旧版服务提示、服务选择器对齐逻辑。
- `(appLayout)/inferenceService/platform/api-call-modal.tsx`:「API 调用」面板。
- `infrastructure/utils/thinking-meta.ts`:模型元数据的前端副本(规则要与后端同步)。
- `Dockerfile`:npm 镜像源上移到 base 阶段。
- 测试:`front/__tests__/markdown-renderer/think-block.test.tsx`、`__tests__/infrastructure/thinking-meta.test.ts`。

**部署**:`docker/docker-compose.yml`、`docker/nginx/conf.d/default.conf`(新增 `/openai/` location)。备用工具:`back/Dockerfile.hotfix`、`cloud-service/Dockerfile.hotfix`。

真机验证通过的(细节见设计文档 16.3):思考开关 × 流式矩阵、存量应用不重新编辑直接运行、端口漂移自愈(三种场景)、对外 API(含官方 SDK)、画布界面、token 用量。自动化测试:后端 pytest 68 项、前端 jest 16 项。

## 4. 未验证的部分(用户说自己测)

以下只改了代码,没有在真机上测过:

1. AI 助手三个接口:`/apps/workflows/code_assistant`、`prompt_assistant`、`prompt_optimize/stream`。
2. 主要页面的前端报错扫描。
3. 昇腾长 prompt、首条推理的压力回归(只做过常规短请求)。
4. embedding / rerank / VL 服务在 cloud-service 上的真实部署(只在镜像内验证了参数不再外泄)。
5. 在线模型(SiliconFlow / DashScope)的思考参数。
6. 对外 API「同名最新服务已停止则顺延」(只有单测)。
7. 全量重建后的前端镜像:只做了启动检查,没有重新跑界面验收(之前的界面验收是在热修镜像上做的,代码相同)。

## 5. 未解决的问题

### 5.1 sampler 补丁会让引擎必崩(已解决,2026-12-19 晚)

- 原问题:补丁把 `k` 转成 `torch.long`(int64),而 `npu_top_k_top_p` 只接受 int32,`top_k=20`(Qwen3 默认)每个请求必崩 `EZ1001`;「top_k 关闭」的 k=None 路径(12-17 生产事故)也在补丁里。
- 处理(经用户拍板「修+验证+切换」):补丁 NEW 块 `dtype=torch.long`/`.to(torch.long)` → int32,并加注释;重建 `0b1a31c-full`(构建缓存命中,约 1 分钟);compose 切镜像并重建容器;平台 API 重启 Qwen3-14B(约 145 秒 Ready)。
- 真机验证(引擎动态端口,容器内直打 `/v1/chat/completions`,model=`lazyllm`):
  - T1 默认采样(generation_config 自带 top_k=20,原必崩分支)→ 200;
  - T2 `"top_k": 0`(k=None,12-17 事故路径)→ 200;
  - T3 `top_k: 50` → 200;T4 再发默认采样 → 200,引擎连续存活;
  - 引擎日志 0 个 EZ1001/EZ9999/Traceback。
- 注意补丁语义:top_k 关闭且 top_p<1 时,k 被补成词表大小 → 大于 1024 走「不过滤」分支,**top_p 会被一起跳过**(不崩溃,但该组合下 top_p 不生效)。Qwen3 默认路径(k=20)不受影响。这是补丁原有设计,未改动。
- cloud-service 现跑在全量镜像上;compose 里留了回滚注释(换回 `0b1a31c-npu-openai` 后 `docker compose up -d cloud-service` + 平台重启服务)。

### 5.2 代码未提交

需要用户审阅后提交。`back/LazyLLM` 子模块是干净的(已还原到主项目指向的提交)。

### 5.3 两个存量应用自身有问题(与本次改动无关,未处理)

- 「测试」:RAG 召回器节点没绑知识库,无法启动调试。
- 「计算机生活问答助手」:意图识别节点用在线模型但没配 API Key,无法启动调试。

### 5.4 其它

- admin 密码在之前的对话里出现过,用户决定暂不修改。不要把它写进任何文件。
- 仓库根目录的空文件 `111` 不是本次产生的,没动。
- 设计文档 16.5 节列了其余已知限制(流式交错时展示顺序、流式响应里 `model` 是 `lazyllm` 等)。

## 6. 接手须知(踩过的坑)

**操作现网**
- **昇腾驱动一次只允许一个容器注册 NPU**:引擎运行期间,任何新容器(哪怕只跑 `npu-smi`)DCMI 初始化都报 `ret=-8020 device is used`、`torch_npu.device_count()=0`;老的注册容器和宿主机不受影响。释放的唯一办法是让持有方停掉引擎(容器重建 / 平台 stop)。所以「在空闲卡上起旁路测试引擎」物理上不可行,涉及引擎的验证只能通过平台服务本身做;设备全空闲后新容器才能注册。
- 重建 cloud-service 容器会停掉里面的推理进程。之后必须在平台上重启服务:`POST /console/api/infer-service/service/stop` 和 `/service/start`,`{"service_id": 30001}`,约 2 分钟就绪(实测 145 秒)。实时状态查 `http://127.0.0.1:31340/v1/inference_services/00000000-Qwen3-14B`。
- 引擎的动态端口(AMS 返回的 `endpoint`,如 37422)只在容器网络内可达,compose 只对外发布 31340/31341;直打引擎验证要 `docker exec docker-cloud-service-1 curl http://127.0.0.1:<port>/v1/chat/completions`,model 名是 `lazyllm`。
- 平台登录入口用 `https://127.0.0.1:30383`(http 的 30382 登录接口会 400);完整 Playwright 流程见持久化记忆 `lazycraft-console-login`(凭据不写入仓库文件)。
- 改了 nginx 配置要 `docker exec docker-nginx-1 nginx -s reload`,否则不生效。
- 在 api 容器里 `from app import app` 会触发「重启所有已发布应用」的副作用。只读探查请用 `Flask(__name__)` + `db.init_app(app)`,数据库地址取 `configs.lazy_config.SQLALCHEMY_DATABASE_URI`。
- 不要在没有挂模型目录的容器里让 LazyLLM 解析模型名,它会去模型站下载整个模型(十几 GB)。需要时挂 `-v /project/LazyCraft/docker/volumes/share_data:/mnt/lustre/share_data:ro`。
- 后端镜像之间替换要持续几分钟,已发布应用会自动重启;调试中的引擎在 api 重启后需要重新启用调试。

**平台接口(验收时用)**
- 登录接口的入参是加密的。拿 token 最简单的办法是用 Playwright 走登录页 `/signin`:填用户名密码 → 点「阅读用户协议」→ 滚到底 → 「同意并继续」→ 提交;token 在 `localStorage.console_token`。之后的接口带 `Authorization: Bearer <token>`。
- 建测试应用:`POST /console/api/apps` `{name, description}`。不要用 `apps/workflows/drag_empty`(只建工作流,不建应用)。
- 同步草稿:先 `GET /apps/<id>/workflows/draft` 拿 `hash`,再 `POST` 同一路径 `{graph, hash}`。
- 运行:`.../workflows/draft/start`(SSE)、`.../draft/run` `{"inputs":["问题"]}`(SSE)、单节点 `.../draft/nodes/<node_id>/run/stream`、`.../draft/stop`。
- API Key:`POST /console/api/apikey` `{description, expire_date, tenant_id}`,删除 `DELETE /console/api/apikey` `{"id": ...}`。
- 删除应用不会级联删除 `newworkflows` 表里的记录,测试数据要手动清。
- 画布在调试中是只读的;自动保存是 8 秒防抖。通过接口改了节点数据后,要先「关闭调试」再「启用调试」,引擎才会用新配置。
- 现成的应用图结构可以参考「问答助手」(开始 → 大模型 → 结束)的草稿。

**跑测试**
- 后端没有宿主机依赖,单测要在镜像里跑:
  `docker run --rm --network docker_lazycraft-network --env-file <(docker inspect docker-api-1 --format '{{range .Config.Env}}{{println .}}{{end}}') --entrypoint bash lazycraft/lazycraft-back:openai-20261219-full -c "cd /app/src && python -m pytest tests/module_tests/test_thinking_control.py tests/module_tests/app/test_engine_service_refresh.py -q -p no:cacheprovider"`
  (18 项 skipped 是正常的:那几项需要 cloud-service 的源码树,镜像里没有。)
- 前端:宿主机没有 `node_modules`。`yarn install` 后跑 jest 还缺两个没写进 `package.json` 的依赖(`@swc/core`、`@testing-library/dom`),要另外装进 `node_modules`。注意 `npm install --no-save` 会改写 `yarn.lock`,装完检查 `git status` 并还原。
- `react-markdown` 是纯 ESM,jest 环境不转译 `node_modules`,测试里要 mock 它。

**全量构建**
- 后端、前端:在各自目录 `docker build --build-arg COMMIT_SHA=$(git rev-parse --short HEAD) -t <tag> .`。前端下载偶发超时,重试即可(已完成的层有缓存)。
- cloud-service:Dockerfile 的基础镜像本机原本没有,要先拉并打 tag:`docker pull registry.cn-hangzhou.aliyuncs.com/lazyllm/lazyllm:0b1a31c && docker tag registry.cn-hangzhou.aliyuncs.com/lazyllm/lazyllm:0b1a31c lazycraft/cloud-service-base:0b1a31c`(现已拉好)。全量构建会带上 5.1 的 sampler 补丁。
- 验收截图留在 `/tmp/lazycraft-acceptance-20261219/`(重启后可能丢失,里面有索引说明)。

## 7. 建议的下一步

1. ~~sampler 补丁处理~~ 已完成(见 5.1),cloud-service 已在全量镜像上运行并验证。
2. 用户自己做功能测试,重点看第 4 节列的几项。
3. 测试通过后审阅并提交代码(含本次 sampler 补丁的 int32 修复)。
