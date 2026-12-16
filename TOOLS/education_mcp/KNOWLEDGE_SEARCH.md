# 教学素材检索

检索教学知识库中已经发布的材料。调用方必须传 scope，一个类别名或类别数组。搜索和打开只访问选中的分库，其他大类可离线或尚未建立索引。

| scope | 材料 |
| --- | --- |
| textbooks | 教材与教师用书 |
| questions | 已逐题入库的题目 |
| papers | 作业、讲义与原卷全文 |
| curriculum | 课标和教研 |
| notes | 学习笔记及知识清单 |
| lesson_plans | 教案 |
| slides | 课件 |
| videos | 带时间标记的已发布视频笔记 |

## 调用

下面是三个独立的 knowledge_search 参数示例。

```json
{"scope":"textbooks","query":"加速度的定义","filters":{"edition":"人教版","volume":"必修一","audience":"student"}}
{"scope":"questions","filters":{"main_tag":"测定匀变速直线运动的加速度","kind":"实验","has_image":true},"view":"teacher"}
{"scope":"curriculum","query":"科学思维","filters":{"kind":"curriculum_standard"}}
```

用 document 和 number 可以指定原卷名及其题号，或直接在 query 中传 11 位题 ID。标签按完整路径或完整末级名匹配；tag_scope 按已存储的小问范围匹配。资料查询也可按 document 标题筛选。课标子类用 curriculum_standard，教研用 teaching_research。edition 根据已发布书名匹配版别，volume 支持人教、鲁教现有册次名称，audience 按现行书名中的教师标识区分学生教材和教师用书。

结果中有 unit_id、index_version、命中字段、各通道的名次和来源。knowledge_open 的 scope、unit_id、index_version 使用搜索返回值。part 可取 full、stem、options、answer、explanation，后四项仅限结构化题。题干视图仅显示题干、选项和可从这两项追溯的题图，教师视图可展开答案和解析。整卷、教参等原始文档保留作者写入的内容。open 可用 offset 和 length 展开长段落，或传当前结果 metadata.images 里的 asset 取得原图的 MCP image 结果。原件有多处来源时，题目的 metadata.sources 保留原卷与各字段的行锚。

mode 可选 lexical、semantic、hybrid、auto。默认 auto 对明确 ID、字段条件和普通词面查询使用 CPU，对同原理、类似或跨场景的意图尝试混合召回。较长的自然语言描述在词面前五条没有原句时也尝试混合。用 $...$ 或 LaTeX 行内界符包裹的完整公式按原表达式精确匹配，保留符号和幂次。Agent 知道用户要找同义改写或教学意图时，建议显式选择 hybrid。两路在限定类别和硬条件下独立召回；按名次倒数融合。相似度是候选依据，判定物理原理时应打开原文核对条件。纯语义模式缺向量时在该类返回不可用；自动/混合模式返回仍可用的词面结果，并列出 semantic_status。空类返回 empty，未建库返回 index_missing，索引中的零命中返回空列表。

## 先筛选候选，再打开原文

找场景时把释放位置、初速、运动方向和所求量放入 query。例如，下面的请求优先列出主考“传送带模型”的题目，也允许主考摩擦力或牛顿第二定律的题目出现。

```json
{"scope":"questions","query":"物块在倾斜传送带顶端由静止释放，比较带面方向","mode":"hybrid","prefer_main_tag":"传送带模型","detail":"preview","limit":10}
```

用户明确限定主考时用 `filters.main_tag`。同一标签的路径、重要程度和小问范围必须同时匹配，卷名与题号也须来自同一个出处。省略偏好时保持原有排序。偏好只对有检索词的普通查题生效，按完整标签路径或末级名称匹配，结果中的 `preferred_tag_match` 标记是否符合。偏好只提高已有候选的名次，前几名可能随之改变。纯语义查询在相似度上加不超过 0.015，其他通道在融合后或词法得分上加 8%。指定主考硬条件后忽略偏好。查题目 ID、公式、纯筛选以及非题目资料时不使用偏好。

| detail | 使用时机 | 读取方式 |
| --- | --- | --- |
| full（默认） | 需要路径、分数或出处 | 每条带 index_version，可直接回读 |
| compact | 比较候选 | 最多 240 字符，带命中字段和图数 |
| preview | 快速初筛 | 最多 96 字符，优先保留命中词附近的完整公式 |

compact 与 preview 共享按类别返回的版本。对结果 `hit`，把 `hit.scope`、`hit.unit_id` 和 `response.status[hit.scope].version` 分别传给 knowledge_open 的 scope、unit_id 和 index_version。文档可换用 `hit.best_chunk.unit_id` 定位原段。打开教材、课件和原卷时优先读取已发布的完整材料，课件优先打开 HTML，再按需回溯原件。摘要中“…”表示有省略，“[公式略]”表示长公式需要回读。先检查原题的条件和图，再判断能否采用。教师查看解析时在两次调用中都传 `view="teacher"`。版本变化提示重新检索。

## 本机检索缓存

检索使用已发布的分库，无需为这次更新重建向量。硬筛选覆盖不超过半库时，只分批取命中的向量。无硬条件时词法与语义仍各自在指定分库内召回。连续无筛选的查询可复用最近常用分库的只读向量矩阵，题面与教师视图隔离。每个服务进程最多一个矩阵，默认预算 192 MiB，按可用内存下降。可在启动前设置 `EKB_SEARCH_CACHE_MIB`，上限 256 MiB，设为 0 可关闭资料矩阵、文档归属和大日志连接复用。此值不含查询向量、SQLite 缓冲及 Python 运行开销。资料矩阵空闲约 180 秒后释放，文档归属按索引和来源版本复用，最多 8 个分库、50,000 个切片。大写前日志分库可短时复用至多两个只读连接，每次重新开启读事务，空闲约 60 秒释放。查询模型首次装载与这些缓存分开计时。

## 召回与阅读粒度

题库以题目 ID 为一条结果。其他类别以文档为一条结果，包括一本教材、一份试卷或一套课件。按已发布资料包合并章节，独立文件保留各自的身份。各通道先在限定范围内给切片评分，文档取最高分，再按文档数截取前几名。纯语义使用余弦相似度，纯词法使用取负后的 SQLite BM25 值。混合检索对同一切片做倒数排名融合，再取文档内最大值。同书多处命中不会累计加分。分数在相同查询和评分方式下比较。

文档结果的 `unit_id` 打开整份已发布文本。长文从开头分页，使用 `next_offset` 接续至末尾。`best_chunk.unit_id` 可直接打开得分最高的段落或课件页，`source` 保留命中位置。`material_paths` 可直接打开完整的已发布文件；有已登记原件时，`original_paths` 提供 PDF、PPTX 等原文件路径。原有切片 ID 也可以继续作为定位引用。此规则直接使用已有索引。

## 使用维护工具

调用 `knowledge_index(action="status",scope=["textbooks","questions"])` 按类别查看来源签名、词法版本、词法单元数、语义映射数、剩余题面/解析或资料段数和最近作业。剩余数是尚未映射的单元部分，完全相同的文本可以共用一条向量。没有当前词法快照时该数为空。

`knowledge_index(action="sync",scope="textbooks",target="both")` 返回已受理的作业 ID 或 ready。target 还可取 lexical 或 vector。源内容已变时先更新词法依赖，再计算相应模型的新向量。本地维护在同一次加载中最多编码 256 段，每批至多 8 个新向量提交一次断点。首批提交后约 90 秒让出模型，等待在线查询时在下一个检查点提前让出；其他建库作业等待时，以 128 个新向量或首批提交后约 60 秒为让出条件。时间条件在批次完成时检查，首批加载、推理和退出另计。待处理类别按调度队列获得模型，剩余工作自动提交后续作业。外部 API 的维护预算仍为每片 64 段。重复 sync 接回已有工作，失败可在解决原因后用相同调用重试。纯查询不触发建库；来源发生变化后，旧版本会返回 refresh_pending 或提示重新搜索。

正式目录为业务根下的 `KNOWLEDGE_BASE/knowledge-search`。正式发布回执会登记涉及类别。批量延迟构建时按小批汇总调用 sync，无须等待后台模型即可结束导入。独立复制的分类 skill 可通过 EKB_MCP_ROOT 指定安装根，缺少绑定时按 needs_sync 回执从 MCP 补登记。

## 建立与刷新索引

索引程序随教育 MCP 载荷放置，使用安装时选择的 Python。词法构建仅需 Python 标准库及 SQLite FTS5。下面在 PowerShell 中以安装根目录为当前路径，两个路径变量替换为本机实际值。

```powershell
& $runtimePython TOOLS/education_mcp/retrieval_index.py --workspace $knowledgeWorkspace --scope textbooks questions papers curriculum notes lesson_plans slides videos
& $runtimePython TOOLS/education_mcp/retrieval_jobs.py --workspace $knowledgeWorkspace --mcp-root $mcpRoot --scope textbooks questions papers curriculum notes
```

第一条在业务工作区 KNOWLEDGE_BASE/knowledge-search 下按类生成 SQLite 和 FTS5 索引。开发或离线检查可传 --index-root。第二条使用已登记的 knowledge-embedding 作业，通过兼容 OpenAI 的 HTTP POST /v1/embeddings 编码资料。每次默认最多编码 64 条新向量，可用 --max-new-vectors 1..512 调整。回执 complete=false 或 deferred=true 表示尚未完成，重复相同命令从已提交的批次接续。整类完成才参与语义检索。词法索引在向量准备期间仍可独立使用。

## 选择 API 和设备

公开安装的词法检索无需嵌入模型。语义检索可以配置下文的外部 embeddings API；选择本地推理时，先运行 `python scripts/setup_models.py Qwen3-Embedding-4B`，在安装收据指定的完整 Python 运行环境安装与设备匹配的 PyTorch、Transformers（支持 Qwen3）及 Accelerate。下载核验完成后才会生成该模型的运行清单。

使用本地模型时由受管作业启动仅绑定 127.0.0.1 的临时 API，随机端口及令牌，使用本地 Qwen3-Embedding-4B 权重、BF16 和最多三个 CPU 推理线程。模型在收到首个实际 HTTP 请求时加载，作业结束回收。已部署常驻服务时，可在 MCP 根的 .local/knowledge-embedding.json 设置 endpoint、model、revision 以及可选的 token_env。以下地址和版本是示例，部署时改成实际值。

```json
{"endpoint":"http://127.0.0.1:8080/v1/embeddings","model":"Qwen3-Embedding-4B","revision":"部署的模型权重与编码配置版本","token_env":"EKB_EMBEDDING_TOKEN"}
```

外部地址须用 HTTPS；配置表示选择将所选类别的索引文本和查询交给该端点。请求为 input 数组及 encoding_format=float，结果必须含正确的模型名、序号与 2560 维浮点向量。查询指令由 MCP 添加一次。服务端应使用与部署版本相符的池化与截断。端点、版本、模型名称或本地设备模式改变后，已有向量需按新身份构建。

可选本机 GPU 档通过同一个配置文件设置 {"device":"cuda"}。该档在支持 BF16 的 CUDA 卡上把后半数 Transformer 层放入 GPU，最多三个 CPU 推理线程处理 CPU 驻留层。单 GPU 并发为一，微批上限为两条、每条最多 512 token。加载前检查约 11 GiB 可用显存，推理时保留至少 3 GiB 空闲显存及 6 GiB 可用系统内存；还须通过运行管理器的桌面余量检查。按 CUDA 事件测得的 GPU 区段时间安排下一微批，目标占空比不超过 25%，采样瞬时利用率可能高于此值。Windows Shell 不响应时本批会中断，下一次可从此前提交的缓存续接。同一管理器中的本地编码作业共用一个独占资源，排队期间可从作业状态查看等待原因 REGISTERED_MODEL_SLOT_IN_USE。独立管理器仍受进程间文件锁保护，等待上限 180 秒。

桌面全 GPU 档使用 `{"device":"cuda-desktop"}`。该配置面向支持 BF16 的单卡设备，完整权重驻留 GPU，每次处理一条输入，最多 512 token。CUDA 时间预算为 15%，GPU 瞬时利用率会随输入长度和采样窗口变化。上一个前向过程产生的休眠跨 HTTP 请求保留，到下一条开始时执行剩余部分。

启动前至少需要 13 GiB 可用显存、16 GiB 可用物理内存。运行中要求可用显存至少 4 GiB、可用内存至少 8 GiB、Windows 提交余量至少 6 GiB，GPU 温度低于 82°C。独立于推理子进程的监测每约 0.35 秒探测一次；Windows Shell 消息超时或同一前台窗口连续两次无响应时回收该模型服务。消息探测只能覆盖部分桌面体验。收到鼠标卡顿反馈时可以取消对应受管作业，再从已提交的断点接续。

切换设备档应在管理器排空后重新注册配置。各本地档分别绑定向量配方；新档首次运行需要构建自己的映射。切回旧档可复用对应缓存。

资料修订或撤下后，重新构建涉及类别的词法索引，再分批更新向量。输入签名未变的词法库可直接复用；--force 可强制刷新。MCP 按模型、编码配置和索引版本读回已发布的向量，旧索引引用会提示重新搜索。历史向量缓存会占用磁盘。每个服务进程最多缓存 64 个查询向量。外部 API 可复用常驻服务，本地临时服务的首次新查询包括启动、检查权重、推理和退出的耗时。
