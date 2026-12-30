# OCR 协作平台

**[查看全部 19 张运行截图](docs/portfolio/gallery.md)**　·　[文件授权](docs/portfolio/screenshots/09-grant.png)　·　[团队配额](docs/portfolio/screenshots/02-pool.png)　·　[超额拦截](docs/portfolio/screenshots/06-denied.png)　·　[结算流水](docs/portfolio/screenshots/07-ledger.png)

支持团队共享 PDF 和图片、在线批注、按页 OCR 识别、全文检索与结果导出。

- **权限管理**　结合角色、团队身份和单文件授权，控制查看、下载、编辑、识别和分享。
- **配额管理**　按个人、团队和成员限制存储空间与识别页数。任务入队时预留页数，完成后按成功页数结算，退还剩余预留。

## 快速启动

在项目根目录使用 Docker Compose v2 运行，首次启动会下载模型。

```sh
docker compose up -d --build --wait --wait-timeout 900
docker compose run --rm --no-deps init accounts
```

第二条命令显示演示账号和初始口令。打开 [本机工作台](http://127.0.0.1:8080) 登录。

[本地安装](INSTALL.md) · [系统架构](docs/portfolio/architecture.md) · [接口文档](docs/api-contract.yaml) · [测试记录](docs/portfolio/validation.md)
