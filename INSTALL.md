# V3 本地安装与验证

可以用 Docker Compose 启动 MySQL、Redis 和识别进程，也可以直接从第 1 节开始，用本机 SQLite 验证权限和配额。

## 用 Docker Compose 启动

使用支持 Linux 容器的 Docker 和 Compose v2。以下命令从解压后的项目根目录运行，会构建镜像并下载模型。首次启动需要等待权重校验完成。

```powershell
docker compose config -q
docker compose up -d --build
docker compose ps -a
```

确认 `init` 和 `models` 已正常退出，`web`、`api` 和 `worker` 健康后，打开 [工作台](http://127.0.0.1:8080)。若本机 8080 已占用，启动前设置 `$env:PDF_WEB_PORT`，访问时使用对应端口。

在私有终端运行 `docker compose run --rm --no-deps init accounts` 查看容器账号 `admin@demo.example`、`user@demo.example`、`viewer@demo.example` 的初始口令。请勿将输出写入日志或截图。停止时执行 `docker compose down`，保留数据卷。容器会启动识别进程，验证排队取消场景时请使用下方本机方案。

## 本机运行前的准备

使用 Windows PowerShell、Python 3.12 和 Node.js 20.20 或 22（含 npm）。在解压后的项目根目录打开两个终端，确认当前目录包含 `pdf_system` 和 `pdf_ocr_module`。使用空白目录和默认 SQLite，避免继承其他项目的 `PDF_*`、`OCR_*` 或 `SE_API_TARGET` 环境变量。首次安装依赖需要联网。

## 1. 启动 API

在终端一创建虚拟环境、初始化数据库并生成本地演示账号。没有 `py` 启动器时，可将首行的 `py -3.12` 换成指向 Python 3.12 的 `python`。

```powershell
py -3.12 -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -m pip install -r pdf_system/requirements.txt -r pdf_ocr_module/ocr_service/requirements.txt
Set-Location pdf_system
$env:PDF_JWT_SECRET = & $py -c "import secrets; print(secrets.token_hex(32))"
& $py -m backend.scripts.init_db
& $py -m backend.scripts.prepare_demo --out "$PWD\samples" --count 1 --password (& $py -c "import secrets; print('Demo9'+secrets.token_hex(8))")
& $py -m uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8000
```

演示账号为管理员 `demo-admin@example.com`、普通用户 `demo-user@example.com` 和只读用户 `demo-viewer@example.com`。口令由终端随机生成并显示，仅在本地使用。重新启动时沿用已有数据库和账号，重设 `$py` 与会话密钥后启动 API，再重新登录。

打开 [健康检查](http://127.0.0.1:8000/health)，确认 `ocr_mounted` 为 `true`。此时可在 [交互文档](http://127.0.0.1:8000/docs) 查看任务接口。识别进程尚未启动，任务会排队。

## 2. 启动前端

在终端二执行以下命令。

```powershell
Set-Location pdf_system/frontend
npm.cmd ci
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

打开 [工作台](http://127.0.0.1:5173)。按 Ctrl+C 可分别停止两个服务。

## 3. 验证权限和配额

保持识别进程关闭。使用普通窗口和隐私窗口分别登录普通用户与管理员，确保演示账号本月尚无用量。

1. 普通用户上传 `pdf_system/samples/D-01-两页正常.pdf`。管理员在 `/admin/users` 将该用户每月 OCR 上限设为 1 页，存储上限留空并保存。
2. 普通用户打开文件，留空识别页码提交两页。预期请求返回 429，刷新 `/quota` 后预留仍为 0。
3. 改为只识别第 1 页。预期预留 1 页、已用 0 页、剩余 0 页。取消尚未处理的任务后刷新，剩余恢复为 1 页。
4. 管理员清空该用户的页数上限并保存，恢复系统默认值。在 `/admin/audit` 筛选“调整配额”核对记录。只读用户可查看自己的用量，不能提交识别任务。

### V3 协作与用量核对

1. 另注册一个普通账号。在 `/teams` 创建团队，邀请新账号加入。新账号接受邀请后，两边核对成员列表。
2. 在 `/team-quota` 查看团队总额度、成员额度和未分配余额。用普通账号上传团队文件，检查团队与个人存储用量。再用该文件提交单页 OCR，核对预留页数。取消排队任务后，在 `/ledger` 查看个人预留和释放记录。
3. 文件所有者向另一账号直接授权后，对方可在 `/collaboration` 查看收到的文件授权。团队成员身份单独管理。管理员可在 `/admin/roles` 检查角色权限，在 `/admin/limits` 查看限流和队列状态。调试时可对照 [OpenAPI 契约](docs/api-contract.yaml) 查阅接口和访问条件。

## 4. 运行自动化检查

另开终端，从项目根目录执行。以下命令覆盖主系统、独立 OCR 的常规测试、[API 契约](docs/api-contract.yaml) 与前端单测和构建，跳过需要 MySQL 或真实权重的测试。

```powershell
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
Set-Location pdf_system
& $py -m backend.scripts.export_contract --check
$env:PYTHONPATH = (Resolve-Path ..\pdf_ocr_module).Path
& $py -m pytest -q -rs backend/tests ../pdf_ocr_module/ocr_service/tests -m "not mysql and not real_ocr"
Set-Location frontend
npm.cmd test
npm.cmd run build
```

只复核配额时，可在 `pdf_system` 目录执行 `& $py -m pytest -q backend/tests/test_quota.py`。主系统已提供测试依赖，独立 OCR 的 `requirements-test.txt` 指定了不同的 pytest 版本。部分 OCR 测试需将 `OCR_TEST_FONT` 设为本地中文字体文件路径。

本机启动时 `PDF_REDIS_URL` 留空，使用进程内计数。Compose 会自动注入 Redis 地址。要复核跨实例限流，需要将 `PDF_TEST_REDIS_URL` 设为专用测试 Redis 地址，在 `pdf_system` 目录执行 `& $py -m pytest -q -rs backend/tests/test_limits_redis.py`，并检查该用例是否被跳过。请勿使用业务数据库。

如需检查容器配置，先安装带 Compose 的 Docker，在项目根目录运行 `docker compose config -q`，再用虚拟环境的 Python 执行 `-m unittest discover -s deploy/tests -v`。这些检查不验证容器已成功启动。MySQL 和浏览器测试的隔离环境配置见 [CI 工作流](.github/workflows/portfolio.yml)。

## 5. 可选的真实识别

先停止两个服务。在终端一保留 `$py`、密钥和 `pdf_system` 工作目录。使用兼容 PaddlePaddle 3.0 的 CPU 环境。以下命令会安装推理依赖，下载两份权重并按[模型清单](pdf_ocr_module/ocr_service/models/manifest.json) 校验。CPU 锁文件会调整部分依赖版本，建议在完成常规测试后执行。

```powershell
& $py -m pip install -r ../pdf_ocr_module/ocr_service/environment-service-lock.txt
Set-Location ../pdf_ocr_module
& $py -m ocr_service download-models
Set-Location ../pdf_system
& $py -m backend.scripts.run_local
```

启动器统一运行 API、识别进程和 Vite。重新提交任务，等待完成后核对页面文字和用量。

默认配置使用 DB 检测和 CTC 解码。随附 PaddleOCR 的独立表格模型分支依赖原仓库未提供的 `table_resnet_vd` 和 `table_mobilenet_v3`。可选 PSE 后处理需另行编译 `pse.pyx`。默认配置不调用这些分支。

## 容器与部署文档

- [README](<deploy/README.md>)
