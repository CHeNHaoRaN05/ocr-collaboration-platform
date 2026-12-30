# OCR 协作平台

多人共用一份文档时，**谁可以看原件，谁能发起识别，识别失败后怎么算用量？** 这个项目把三个问题放进同一条可复现的业务流程。上传 PDF 或图片后，用户可以在团队中共享文档、在线阅读与批注、按页识别、搜索结果和导出文件。管理员可以调整角色、核对用量、追溯授权与扣费。

[安装与本地演示](../../INSTALL.md) · [运行架构与数据关系](../../docs/portfolio/architecture.md) · [OpenAPI 契约](../../docs/api-contract.yaml) · [部署说明](../../deploy/README.md) · [并发验证方法](../../docs/portfolio/benchmark.md)

## 团队还剩 499 页，为什么第二次识别被拒绝？

这份登记表由项目成员甲上传。该成员的月度专属额度为 1 页，首次识别后已用完。第二次提交返回 HTTP 429，页面仍能查看第一次的结果。个人流水确认只结算了 1 页。

![团队总额、成员专属额度与共享余额](../../docs/portfolio/screenshots/02-pool.png)

[查看文件授权](../../docs/portfolio/screenshots/09-grant.png) · [查看超额提示](../../docs/portfolio/screenshots/06-denied.png) · [核对四条流水](../../docs/portfolio/screenshots/07-ledger.png) · [浏览全部 19 张截图](../../docs/portfolio/gallery.md) · [查看协作与计费过程](../../docs/portfolio/walkthrough.md) · [查看验证记录](../../docs/portfolio/validation.md)

## 用两个账号验证

1. 文件所有者建一个团队，邀请另一个普通账号担任访客，加入一份两页 PDF。访客可以预览，无法下载原件。所有者为访客单独授予限时识别权限，下载权限保持关闭。
2. 把所有者的成员月额度设为 1 页，个人与团队总额度留足。访客尝试识别两页，接口拒绝请求，额度不变。选择一页重新提交，在文件所有者的流水中查看预留。
3. 在识别进程尚未启动时取消排队任务。查看同一任务编号的退还记录，再检查成员和团队的可用页数。启动识别进程后再次提交，查看识别结果与实际用量。
4. 撤销文件授权。访客仍能通过团队预览，再次提交识别将被拒绝。管理员可在审计日志中按操作和账号核对变更。

## 读代码的入口

- [文件鉴权](../../pdf_system/backend/core/principal.py) 按请求读取实时角色。多个[自定义角色](../../pdf_system/backend/modules/rbac/service.py)的权限取并集，再受系统角色限制。所有权、团队角色和有效的文件授权提供资源权限。动作需同时通过账号与资源两层检查。预览走逐页渲染，原件使用独立的下载授权。
- [任务入队](../../pdf_system/backend/modules/ocr/quota.py) 按文件所有者计费，在一个数据库事务中检查个人、团队和成员额度。[配额池](../../pdf_system/backend/modules/pool/service.py) 支持划拨专属额度与回收。任务结束时按[结算逻辑](../../pdf_ocr_module/ocr_service/accounting.py)退还未使用页数，保留预留月份。
- [对账](../../pdf_system/backend/modules/ledger/service.py) 支持定时检查与管理员手动检查。管理员可以追查异常、记录处置原因并在适用时补偿差额。
- [请求限流](../../pdf_system/backend/modules/limits/service.py) 支持 Redis 跨进程计数。登录用户的请求同时计入本人及所属团队的分钟预算。全局排队容量与[运行并发](../../pdf_ocr_module/ocr_service/queue_limits.py)由数据库协调，工作进程用租约防止重复领取。
- [跨模块测试](../../pdf_system/backend/tests/test_portfolio_flow.py) 串联团队、文件授权、动态角色、超额拒绝和取消结算。[浏览器用例](../../pdf_system/frontend/e2e-live) 使用真实 API，[持续集成](../../.github/workflows/portfolio.yml) 定义自动检查。

## 启动方式

前端使用 React、TypeScript 和 Vite，后端使用 FastAPI 与 SQLAlchemy。开发时可使用 SQLite，容器方案使用 MySQL、Redis、独立 OCR 进程和 Nginx。模型、私有账号与运行数据不随源码分发。首次安装需要联网下载依赖，真实识别还需准备模型。

在支持 Linux 容器的环境中，从项目根目录运行以下命令。原生安装、生成演示账号及不启动识别进程的验证方式见 [INSTALL.md](../../INSTALL.md)。

```sh
docker compose config -q
docker compose up -d --build
docker compose ps -a
```

默认容器入口为 [本机工作台](http://127.0.0.1:8080)。请使用合成文档演示，避免在截图、日志或公开仓库中暴露令牌与账号口令。
