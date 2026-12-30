# OCR 工作台本地部署

在含 `compose.yaml` 的项目根目录操作。使用 Linux 容器、x86-64 CPU 和支持 `--wait` 的 Docker Compose。Windows 上先启动 Docker Desktop 的 Linux 引擎。主机无需 Python、Node.js、CUDA 或独立的 MySQL、Redis 服务。

## 启动与登录

首次构建会拉取基础镜像、安装前后端依赖和 Paddle CPU，并下载两份模型。请先确认 Docker 数据盘有足够空间。以下检查不拉取镜像。

```sh
docker info
docker system df
docker compose config -q
```

在项目根目录执行一次启动命令。

```sh
docker compose up -d --build --wait --wait-timeout 900
```

启动成功后访问 [工作台](http://127.0.0.1:8080)。只有 nginx 映射宿主机回环端口，网页与 `/api/v1/` 共用一个地址。占用 8080 时可在 PowerShell 中先执行 `$env:PDF_WEB_PORT="18080"`，再启动并访问对应端口。

在私有终端查看管理员、普通用户和只读用户的初始邮箱与随机密码。

```sh
docker compose run --rm --no-deps init accounts
```

请勿将口令输出保存到日志、截图或分享文件。修改密码后应使用新密码。再次启动只补建缺少的账号，不重置已有用户。若要在同一台机器单独演示另一套系统，指定不同的 `PDF_WEB_PORT`，并在该套系统的每条命令中使用相同的项目名，例如 `docker compose -p pdf-ocr-second up -d --build --wait`。

## 启动顺序与持久化

1. `secrets` 在无网络容器内生成 MySQL 管理与应用口令、Redis 口令、JWT 密钥和三份演示口令。凭据保存在项目专属命名卷，API 和 worker 不挂载 root 口令或演示口令。能管理本机 Docker 的用户仍可查看卷内内容。
2. MySQL 8.4 和 Redis 7.4 分别通过应用账号 SQL 查询和认证 PING 后，`init` 调用项目的 `backend.scripts.init_db` 创建主系统和 OCR 表。建表操作可重复执行，已有表的列变更需要单独迁移。
3. API 和 worker 共享 `/data`、MySQL 数据库和 OCR 配置。启动脚本在进程内生成 `PDF_DATABASE_URL`、`PDF_REDIS_URL` 和 `PDF_JWT_SECRET`，通过主系统配置同步 `OCR_*`。Redis 负责共享请求计数，任务队列和租约存储在 MySQL。
4. `models` 按 [模型清单](../pdf_ocr_module/ocr_service/models/manifest.json) 下载检测与识别权重。校验通过后才原子替换，缓存有效时直接复用。worker 以只读模式挂载权重，通过项目的 `PaddleBackend.warmup()` 完成真实 CPU 检测和识别预热，然后循环调用 `Worker.run_once()`。本配置提供官方通用识别，未包含额外的手写检测器或自训权重。
5. 前端由 Node.js 构建，nginx 提供静态文件和同源反向代理。API 健康检查确认 OCR 挂载和 MySQL 配置，网页检查首页及代理。worker 健康标记表示当前容器已完成模型预热。任务处理结果需另行验证。

使用 `docker compose ps -a` 查看状态。正常情况下 `secrets`、`init`、`models` 以 0 退出，其余五个服务显示 healthy。停止并保留所有命名卷可执行 `docker compose down`。再次启动时使用同一项目名。请成套保留数据、权重与密钥卷，单独删除凭据卷会导致数据库口令失配。构建上下文采用文件白名单，不复制本机开发库、虚拟环境、已有模型、项目文档或 `.env`。

## 验证与排查

离线检查需要 Python 3.12 和 Docker Compose CLI，可在引擎关闭时运行。测试仅使用临时文件、模拟下载和解析后的 Compose 配置。

```sh
docker compose config -q
python -m unittest discover -s deploy/tests -v
```

以下命令适合在刚启动的独立演示项目执行。它使用初始账号经 nginx 登录，上传合成图片，提交一页任务，轮询至成功并核对识别文字。它会写入测试文件和审计记录，并占用一页额度。

```sh
docker compose run --rm --no-deps init smoke
```

启动超时或识别失败时，先确认 `docker info` 能连接引擎，再检查服务日志。模型校验失败时，检查能否访问清单中的 HTTPS 地址，恢复后重复启动命令。只校验已下载文件可执行最后一行。

```sh
docker compose ps -a
docker compose logs --tail 80 models init worker api web
docker compose run --rm --no-deps models python deploy/prepare_models.py --check-only
```

## CI 与脱敏快照

[Portfolio 工作流](../.github/workflows/portfolio.yml) 在推送和拉取请求时检查 Compose、部署脚本、OpenAPI、后端测试、MySQL 8、Redis、前端构建与浏览器流程。默认跳过大模型推理。手动运行时勾选 `paddle_smoke` 即可在独立 Linux runner 上构建完整部署、下载模型并执行上述单页验证。

脱敏快照应保留根目录的 `compose.yaml`、`.dockerignore` 和 `pytest.ini`，以及 `deploy/`、该工作流、`docs/api-contract.yaml`、主系统和 OCR 模块的源码与测试。保留前端锁文件、OCR 依赖锁、配置、清单、第三方推理源码、字典和许可文件。新环境自动生成凭据，无需复制本机数据、账号、密钥、依赖目录或模型。
