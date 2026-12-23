# Cloud Asset Manager（云资产管理平台）

轻量级自托管云资源与机房资产台账，面向运维团队和个人管理员。首个公开版本：**v0.5.8**。

## 功能

- 华为云多账号、跨区域资源清单（Config）和 ECS 详细采集；各产品专用字段。
- 云服务器与全部资源分类浏览、搜索、筛选、Excel 导出、列宽及布局按用户保存。
- 机房 Excel 自定义表头、多工作表资产清单；支持手工维护。
- 定时与手工同步、同步记录、资产变更、已删除资源本地退役、异常筛选。
- 独立登录、用户管理和菜单权限，初始空库，云账号 AK/SK 加密保存。

仅调用云端查询接口；不会创建、修改、关机或删除云资源。目前支持华为云；不宣称支持其他云厂商。

原生 HTML/CSS/JavaScript + FastAPI + SQLite + Huawei Cloud Python SDK，Docker Compose 单实例部署。

> **安全提示：** 本版本为首次公开开发版。建议使用独立最小权限只读 AK/SK、安全 HTTPS 内网反代或 SSH 隧道。初始管理员配置与加密密钥仅保留在本机，不提交仓库。登录会话固定 12 小时，无空闲超时；尚不包含计划中的 v0.5.9 功能。

## 快速开始

```bash
git clone https://github.com/klein-lee/cloud-asset-manager.git
cd cloud-asset-manager
```

按下方首次部署步骤生成本机配置并运行。默认访问 `http://127.0.0.1:8090`。

[版本历史](CHANGELOG.md) · [MIT 许可证](LICENSE)

## 1. 在 Linux DevOps 服务器部署

前提：Docker Engine、Docker Compose v2、可访问官方 Python 镜像/包仓库及华为云 API 的网络。部署目录建议 `/data/cloud-asset-manager`。从 GitHub 下载源码或克隆仓库后，进入该目录（包含 compose.yaml）。

首次配置（执行一次，不要在后续升级时重复生成密钥）：

```bash
umask 077
cp .env.example .env
ADMIN_PW="$(openssl rand -hex 24)"
ENCRYPTION_KEY="$(openssl rand -base64 32 | tr '+/' '-_')"
sed -i "s|^ASSET_ADMIN_PASSWORD=.*|ASSET_ADMIN_PASSWORD=${ADMIN_PW}|" .env
sed -i "s|^ASSET_ENCRYPTION_KEY=.*|ASSET_ENCRYPTION_KEY=${ENCRYPTION_KEY}|" .env
chmod 600 .env
unset ADMIN_PW ENCRYPTION_KEY
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8090/health
```

初始管理员账号默认 `admin`，首次登录密码见服务器本地 `.env`。初始化后通过平台右上角修改密码。不要将 .env 发送到聊天、邮件或仓库。端口默认只绑定到服务器 127.0.0.1，**不会直接暴露给公网**。

在 Windows PowerShell 使用 SSH 隧道访问（替换自己的账号与服务器地址）：

```powershell
ssh -L 8090:127.0.0.1:8090 <SSH用户>@<DevOps服务器地址>
```

浏览器访问 http://127.0.0.1:8090，输入管理员账号和密码。若有内网 Nginx，可用 HTTPS 域名反代到 127.0.0.1:8090（保持原配置的 TLS、安全组及访问白名单）。示例片段，放在已经配置证书的 server 中：

```nginx
location / {
    proxy_pass http://127.0.0.1:8090;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    client_max_body_size 5m;
    proxy_read_timeout 90s;
}
```

本版本使用用户名密码和会话 Cookie。不要通过不受保护的 HTTP 或公网直接访问；推荐 SSH 隧道或 HTTPS 内网反代。HTTPS 反代务必将 ASSET_COOKIE_SECURE=true 加入 .env 并重建容器；后续可增加 LDAP/SSO 和独立管理审计。

## 2. 华为云账号配置

1. 在每个华为云账号创建专用 IAM 用户，启用编程访问，生成独立 AK/SK。
2. 仅授予需要采集的区域与企业项目的 ECS 列表查询权限；若采集 EVS 磁盘容量，还需要相应 EVS 查询权限。不要赋予创建、删除、停止、重启等权限。
3. 网页 **云账号管理 → 添加云账号**，填写台账中一致的账号名称、指定 region ID（例如 cn-east-3）、AK/SK，保存。
4. 点 **测试连接**，成功后点 **同步**，同步记录可查看各个区域的结果。
5. 在 **系统设置** 设置采集周期（默认 6 小时，0 停用）。程序常驻时，后台每 30 秒检查是否到达下一次采集周期。

SDK 的地区映射需要支持所填 region；实际 IAM 项目及企业项目授权范围需覆盖目标资源。如果仅授权部分企业项目，此版没有单独企业项目选择器，不保证能获取该账号所有资产。账户的 AK/SK 必须对应同一账号，不能把现有账号替换成另一租户的凭证；如新增租户，请新建账号。

### 启用 Huawei Cloud Config 全账号资源清单

1. 在华为云“配置审计 Config”检查资源记录器是否已开启、所需类型是否均在记录范围；如未配置，由你自行评估权限、OBS/SMN 相关配置及费用后开启，本工具不会自动开启或修改云账号设置。
2. IAM 采集用户需有 `rms:resources:list` 和 `rms:resources:get` 查询权限。华为云“我的凭证”获取 **账号 ID（domain ID）**，不是项目 ID。
3. 编辑云账号，勾选“启用 Config 跨区域资源清单”；选择中国站（cn-north-4）或国际站（ap-southeast-1），配置账号 ID。ECS 区域仍用于 ECS 详细接口，与 Config 全账号范围不同。
4. 测试连接，然后立即同步。在配置审计资源清单核对类型与数量；Config 存在同步延迟、覆盖限制，不保证实时或绝对完整。
5. Config 查询失败或整个响应为空时保留旧台账；对应范围的完整成功非空清单中缺失或已明确删除的资源在本地自动退役，现行列表、统计和导出不再展示，历史保留；不调用云端删除接口。云端状态 Normal 仅表示保有，不代表服务运行健康。同步日志的记录数为各接口原始采集数量，不等于去重后的资产总数。
6. 若 Config 不支持资源，可手工登记；后续为有特殊需求的产品补充各产品 SDK，如 RDS 容量、OBS 使用量、EIP 带宽、证书到期日、账单等。

官方文档：
- https://support.huaweicloud.com/api-rms/rms_04_0104.html
- https://support.huaweicloud.com/usermanual-rms/rms_03_0101.html
- https://support.huaweicloud.com/usermanual-rms/rms_06_0100.html

## 3. 资产台账及保护机制

- 以内部账号 ID + region ID + ECS 实例 ID 唯一标识；新增、更新不覆盖手工字段（类型、部署服务、负责人、环境、备注）。
- 完整扫描成功才按区域应用变更；失败的区域保留原数据。对应区域 ECS 完整成功采集后未发现的实例自动退役，仅从本地现行台账移除并保留历史；采集不完整、错误或范围不明确时保留原数据。
- ECS 返回的 CPU、内存、状态、规格、IP 与镜像元数据按云端信息显示，操作系统不保证等于实例内实际升级版本。
- 磁盘容量优先通过 ECS 挂载磁盘详情查询，备用 EVS 查询（若权限不足或字段缺失保持空，任务会显示部分成功）。可以通过 `COLLECT_DISKS=false` 禁用这项附加查询。
- GPU 仅显示 ECS 规格返回的 GPU 描述；不执行 SSH、nvidia-smi。公网 IP 来自 ECS 网络地址中的 floating IP；不保证覆盖所有 egress IP。
- 正常同步只调用查询接口，不会更改、关机或释放云资源。
- 账号 AK/SK 使用 Fernet 加密后写入数据库，API 响应不回显。加密密钥放在 .env，与数据库备份均需严格保护。

## 4. Excel 迁移

建议先完成真实 ECS 同步，网页点击 **导出台账**，使用导出的 `cloud-assets.xlsx` 作为模板。

将旧台账人工维护字段复制到对应的账号、区域 ID、实例 ID 行。导入只更新非空人工字段，不会覆盖云端字段，不会创建新资产。Excel 内容须为标准 xlsx，文件上限 5 MiB。未匹配行显示数量，请核对原表的账号别名和地区名称。

机房资产 Excel 导入支持自定义表头及多个工作表；默认首个非空行为表头，可选择表头行号。按实际表头显示、编辑、搜索及导出。重复导入不会覆盖原有记录；表头不同形成独立清单。

## 5. 维护

```bash
docker compose logs --tail=100 cloud-asset-manager
docker compose restart cloud-asset-manager
# 升级代码和依赖后
docker compose up -d --build
```

数据库在 Compose 命名卷 `assets-data` 中，重建容器不会丢失；**切勿执行 docker compose down -v**，否则数据卷会被删除。定期备份 SQLite 与 .env（分开妥善保存，密钥必须保留，否则旧密文无法解密）。

在线数据库一致性备份示例：

```bash
umask 077
docker compose exec -T cloud-asset-manager python -c 'import sqlite3; src=sqlite3.connect("/data/assets.db"); dst=sqlite3.connect("/tmp/assets-backup.db"); src.backup(dst); dst.close(); src.close()'
docker compose cp cloud-asset-manager:/tmp/assets-backup.db "./assets-backup-$(date +%F).db"
docker compose exec -T cloud-asset-manager rm -f /tmp/assets-backup.db
chmod 600 ./assets-backup-*.db
```

单 worker 部署，避免不同进程同时触发同步。若扩容为多实例，需要独立调度器、共享数据库及分布式锁。

## 6. 测试状态与待验收

已验证：FastAPI 接口、SQLite 增量建表、v0.1 账号表升级、密钥加密、ECS 合并与失败保护、Config 模拟全量合并、未知资源类型归类、ECS 去重、手工资产独立保存、资产编号去重、退役、Excel 批量新增和导出。浏览器验证演示台账资源分类筛选以及手工新增保存。

公开发布以开发版本 V0.5.8 为基线；仓库提供离线自动化测试，具体云账号的查询范围、权限和字段须在部署后核验。因此先部署一个测试账号（只读权限），核对云控制台 ECS 数量、CPU/内存、IP、磁盘容量，确认分页和字段映射正确，再接入生产账号。

官方 API 参考：https://support.huaweicloud.com/api-ecs/zh-cn_topic_0094148850.html

离线测试（已有依赖时）：`python -m unittest discover -s tests -v`（测试依赖 httpx）。
