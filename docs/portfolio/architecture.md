# OCR 协作平台的架构与数据关系

识别请求涉及两个不同的账号。**提交者**决定能否操作文件，**文件所有者**承担识别用量。若文件属于团队，同一笔识别还会占用团队额度和所有者在该团队的成员额度。

## 运行架构

![浏览器、应用服务、请求限流、数据库、文件存储和独立识别进程](diagrams/runtime.svg)

[应用入口](../../pdf_system/backend/main.py) 将业务路由与 OCR 接口挂载到同一应用。[挂载代码](../../pdf_system/backend/modules/ocr/mount.py) 让 OCR 接口复用主系统的身份校验。API 和独立识别进程使用同一数据库、同一文件目录。[文件镜像](../../pdf_system/backend/modules/ocr/bridge.py) 复用原文件 ID 和存储键，避免复制原件或重复计算存储量。

三个环节分别控制流量和资源占用。

- **请求到达时**，[限流中间件](../../pdf_system/backend/modules/limits/service.py) 检查当前分钟的请求预算。[Redis 脚本](../../pdf_system/backend/modules/limits/counter.py) 先检查全部适用限额，再一起增加计数。未配置 Redis 时，计数只在单个 API 进程内共享。已配置的 Redis 不可用时，受限请求返回 503。
- **任务入队时**，[创建任务](../../pdf_ocr_module/ocr_service/api.py) 与[预留配额](../../pdf_system/backend/modules/ocr/quota.py) 共用数据库事务。系统核对文件是否已有活动任务、队列是否已满、各级额度是否足够。任一检查失败都会回滚本次入队。
- **领取任务时**，[并发控制](../../pdf_ocr_module/ocr_service/queue_limits.py) 按文件所有者和团队统计持有有效租约的运行任务。[队列](../../pdf_ocr_module/ocr_service/queue.py) 从尚有并发余量的任务中选取下一项。[识别进程](../../pdf_ocr_module/ocr_service/worker.py) 定时续约，按页保存结果。写入时检查租约令牌，防止失效的进程覆盖后续结果。

## 文件授权

![用户与自定义角色、团队成员、团队文件、指定用户授权以及分享链接的关系](diagrams/permissions.svg)

以普通账号为例。[角色服务](../../pdf_system/backend/modules/rbac/service.py) 合并多个自定义角色允许的动作，并受系统角色限制。[文件鉴权](../../pdf_system/backend/core/principal.py) 再检查文件所有权、[团队角色](../../pdf_system/backend/modules/teams/service.py)和[指定账号授权](../../pdf_system/backend/modules/acl/router.py)。用户必须能查看文件，并且目标动作同时通过账号权限与文件权限两项检查。

例如，某用户的账号允许查看、下载和识别，但他在团队中是访客，且没有额外授权。此时可通过预览接口逐页查看，不能下载原件。若所有者为他追加该文件的下载权限，他可以下载。若管理员再从该账号的全部自定义角色中移除下载权限，即使原有文件授权仍在，也不能下载。

团队角色与指定账号授权可以分别提供同一个动作。撤销一条文件授权后，仍需检查团队本身是否提供该动作。分享链接则走[访客访问入口](../../pdf_system/backend/modules/share/router.py)，按链接有效期、提取码和下载选项处理。

## 识别账务

![个人账户、流水、识别任务、任务页与团队预留之间的关联](diagrams/accounting.svg)

图中仅展示关键表和字段。实线表示模型声明了外键，虚线表示应用按业务键关联。以任务编号为例，彻底删除文件可能清理任务，但历史扣页记录仍通过原任务编号追溯。

### 团队配额怎么计算

[团队配额服务](../../pdf_system/backend/modules/pool/service.py) 对存储字节和月度页数分别计算。已有用量包括成功页与待结算预留。固定分配成员尚未使用的份额也要为其保留。

假设团队本月上限 100 页，所有成员合计已用和预留 30 页。其中一名成员获固定额度 40 页，已经占用 15 页。团队总剩余为 70 页，该成员还有 25 页固定额度，其他共享额度的成员还可合计申请 **100 − 30 − (40 − 15) = 45 页**。如果某位共享成员个人只剩 8 页，即使团队还有 45 页，他的文件本次最多也只能新增 8 页。

[个人策略](../../pdf_system/backend/models/quota.py) 存在 `quota_policies`，团队和成员策略存在 [`pool_policies`](../../pdf_system/backend/modules/pool/models.py)。一份团队文件只有一份原件。移出团队后文件归属不变，已结算的识别用量保持原来的团队归属。

### 取消时怎么结算

假设一份团队文件提交 5 页，已成功保存 3 页后取消。

1. 入队时，个人账户预留增加 5 页。团队任务记录保存文件所有者、团队、入队月份和 5 页预留。
2. 取消时，[结算逻辑](../../pdf_ocr_module/ocr_service/accounting.py) 统计服务器已保存的成功页。个人预留减少 5 页，已用增加 3 页，另 2 页额度退回。团队任务记录的 `succeeded` 从空值改为 3。
3. 个人、团队和成员三个口径的净占用分别增加 3 页。团队与成员用量基于同一行记录汇总，团队合计只增加 3 页。
4. 再次结算时按任务编号检查 `job_close`。已有关闭标记时跳过扣页。任务即使跨月完成，也记回入队时的 UTC 月份。

[个人流水](../../pdf_system/backend/modules/quota/service.py) 分别记录预留、转出预留、转入已用和退还。核对余额时，`job_close` 仅用作关闭标记，不能把它的页数再计入用量。

[周期对账](../../pdf_system/backend/modules/ledger/checks.py) 按账户和月份重算已用与预留，检查重复流水、异常预留及余额差异。只有原始流水完整、任务都已闭合且没有其他异常等条件满足时，系统才允许按流水校正余额。若任务已经结束却没有关闭标记，[终态补结算](../../pdf_system/backend/modules/ocr/mount.py) 会尝试重新处理该任务。

## 图件维护

在仓库根目录运行 `python docs/portfolio/diagrams/render.py` 可重新生成三张 SVG。脚本用 Python 标准库读取模型源码，核对图中选用的列、主键和外键声明，无需启动服务。图中布局、关系基数与业务说明由人工维护，表结构或记账规则变更后需一并复核。
