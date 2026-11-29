# 连接与派工操作

主会话负责宿主操作。运行管理器负责设备准入和业务写入互斥。把辅助脚本的 SQLite 文件放在本地可写的任务调度目录；同一宿主会话中的协调者共享它。每个输入为一个 JSON 对象，命令行用 `python dispatch_attempt.py <journal.sqlite3>` 从标准输入读取，长任务使用 `with journal(path) as db`，在同一协调进程内调用 `handle(db, request)`。命令行协调器也可保持一个 `--stream` 进程，以每行一条 JSON 交换事件。两种方式均在每次状态更新提交后返回。

## 核查连接

在已有的 inspect 回执中保存服务版本、实例标识、runtime_jobs 的动作枚举及输入定义摘要。比较当前宿主暴露的动作与参数，尤其是 capacity、claim_agent、heartbeat_agent、release_agent 和 agent_lease_id。实例变更、目录不符或恢复时重查一次。宿主只能显示部分 schema 时标记为部分核验。服务端摘要使用 inputSchema 的 UTF-8 JSON、键排序、无额外空格、ensure_ascii=False。只读探针用 capacity；检查暂停状态用原 task_run_id 的 inspect。

发现版本交接差异时，使用宿主已支持的清单刷新或连接重建，再取一次结果。宿主缺少刷新能力时，可使用**本机已登记**的 runtime_manager/bootstrap.py 的 existing_client 与 task_run 接口：先核对正式安装清单和模块哈希、运行管理器注册表指纹、业务工作区及任务/采样身份，再记录实际采用的通道。请勿用调试目录中的同名程序替代。身份或版本无法核实时保存等待原因，继续其他独立可执行工作。

## 每个批次的状态

所有操作均提供 `task` 和 `capture`（对应两个 32 位小写十六进制 ID）。intent 和 launch 复用现有 `managed` inspect 回执及宿主观测，包含 `host_limit` 和 `host_active`。后者列出占位的子代理，含初始化和收尾，排除主会话；同一代理始终使用相同名称，可直接使用宿主返回的完整代理名。宿主列表不可用时省略它以请求核对。不同协调者通过同一个 SQLite 事务登记启动意图。

| op | 输入与后续操作 |
| --- | --- |
| intent | 加 batch、work_key；收到 claim 时，用返回的 token 与 expected_capture_id 调用 claim_agent，续租时同样传当前采样段。原先的同一令牌可安全重查。sealed 对应已有收据；reconcile 要求核实旧尝试。 |
| launch | 加 token、真实领取回执中的 lease。收到 spawn 后，在主会话事件循环中按 host_name 派发一次。用户暂停优先于尚未发出的宿主操作。其他返回值均不触发启动。 |
| started | 宿主接受后记录 token 和 host_ref。回复丢失时，先按确定的 host_name 查询已有子代理，再补登记。 |
| delivered | 核验输出的输入身份、页段和内容后，登记 token、receipt_sha256，再 release_agent。业务质量门槛沿用各线路。 |
| exit | 在宿主明确退出后登记 token。exit 和 delivered 可任意顺序抵达。已退出但缺少收据的批次仍需核查磁盘。 |
| retire | 仅用于已核清无有效结果的尝试。传 token、reason 和管理器终态 lease；宿主明确拒绝启动时传 spawn_rejected=true。启动结果未知时继续查证。终态采样段中、从未送出启动的意图若按原令牌 inspect 确认没有租约，可传 lease=null 和该次 managed 回执。 |
| stop / status | stop 先持久封住当前 task/capture 的新派遣，再按用户要求排空或取消。status 列出该任务需对账的尝试和本采样段的停止标记。用户后来明确恢复时，复用 task、更换 capture，先核旧批次。 |

收到 wait_host 或 wait_lease 时，记录实际原因并等待对应事件。租约已领取而宿主暂满时可立即释放这份尚未使用的租约，按终态凭据 retire；宿主拒绝时同样回收。管理器的 DRAINING 表示仍有在途调用，需等释放确认。对已有尝试按 `runtime_jobs(inspect, task_run_id, agent_lease_id)` 查询单个令牌；旧服务缺少该字段时，结合原回执、任务活动列表和宿主结果复核，保持不确定尝试的独占。异步消息和重连以原批次/令牌去重。只有任务开放、上游就绪且两层均有空位时才开始计补位耗时。

