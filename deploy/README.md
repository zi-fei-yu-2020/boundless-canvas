# 无界画布部署指南

网站是 FastAPI，前端不用打包。Python 在 3.12 上运行过。

```
浏览器 → Caddy → 网站 → 管理员共享接口或用户个人接口
```

图片、成片和任务记录都在网站这台机器上。

## 账号与登录

- 管理员和普通用户都用用户名与密码登录。初始管理员由 `config.json` 中带 `"admin": true` 的账号指定，`name` 是用户名，`password` 是密码。建议首次部署只配置管理员，其他账号在「管理 → 用户管理」中添加。
- 注册默认开放。若只允许管理员添加用户，请在对外开放站点前关闭「开放注册」。新注册用户初始没有共享接口权限。「用户管理 → 新用户默认权限」可设置自动授权、每日额度和预算。开启共享会消耗站点的服务商余额。已有用户需单独应用默认权限或批量授权。
- 「管理 → 接口权限 → 允许用户自配接口」默认关闭。开启后，普通用户可使用自己的地址和密钥。关闭后，已有配置保留，普通用户仅可使用已授权的站内资源。该开关保存在数据卷的 `site.json`。
- 数据卷中的 `friends.json` 保存注册开关、普通账号的加盐密码摘要、权限和已注销的用户名。网页不会改写挂载的 `config.json`。请妥善保护含有管理员密码的配置文件，并和完整数据卷一起备份。

## 从旧版升级

**升级到 v2.0.0 前请停服并备份整个数据卷、`config.json`、`.env` 和 Compose 覆盖文件**，回退也要用这份备份。需要留意：

- **共享接口密钥改为加密保存。** 启动时自动把 `channels.json` 里的明文密钥加密。旧版本读不懂加密后的内容，回退时必须用升级前的数据卷副本。`channels.json` 损坏时程序会停止启动，不再当作空配置覆盖。
- **端口默认只绑定本机。** 原来直接用 `IP:18117` 访问的部署，需要在 `.env` 里加 `CANVAS_BIND=0.0.0.0`。
- **容器改用普通账号（UID 10001）运行。** 启动时自动移交数据目录。如果它读不到 `config.json`（例如权限是 600 且归别的账号），会继续用 root 运行并在日志里说明；执行 `sudo chown 10001 config.json` 后重启即可。
- **显卡相关功能和代码已移除。** `H3_BACKEND`、`H3_MANUAL_GPU`、`H3_IDLE_*`、`H3_COMFY_*`、`H3_BARK_URL` 不再读取，配置里的 `per_user_queue`、`total_queue` 不再使用。旧作品照常查看。

**从 v0.1.x 升到 v1.0.0**　保留原有 Compose 项目名、数据卷和端口配置。等生成和导出完成，暂停服务并备份完整数据卷、`config.json`、`.env` 和 Compose 覆盖文件。将镜像版本设为 `CANVAS_VERSION=1.0.0` 后按 [Docker Compose](#docker-compose) 一节更新。固定版本的部署以后需要手动调整版本号。原先使用显卡的用户需要重新选择视频接口。

升级后核对 `/health`、用户权限、历史作品、画布和个人默认模型。若要回退，先停止新版并另行备份新数据，再用升级前的卷副本、配置和旧镜像恢复。两个版本不能同时写入同一个卷。

### 从 h3-video 迁移

从 `h3-video` 的 Docker Compose 部署升级到无界画布时，请先确认没有运行中的生成或导出任务。**不要执行 `docker compose down -v`**。保留旧目录和镜像，使用独立的新目录，方便回退。

1. 在旧项目目录查看原卷名。记下挂载到 `/var/lib/h3-video` 的那一行。若使用宿主机目录挂载，请在新配置中保留原来的绝对路径。

   ```bash
   docker inspect --format '{{range .Mounts}}{{println .Destination .Name .Source}}{{end}}' "$(docker compose ps -q h3-video)"
   ```

2. 在旁边克隆新仓库，将原来的 `.env`、`config.json` 复制到新目录，保留文件权限。仅在新目录的 `.env` 中更新容器路径，保留其余配置。若有反向代理，把覆盖文件中的服务名改为 `boundless-canvas`，保留原端口绑定。

   ```dotenv
   H3_CONFIG=/etc/boundless-canvas/config.json
   H3_DATA=/var/lib/boundless-canvas
   ```

3. 在新目录运行以下命令。默认目录名下的新卷是 `boundless-canvas_data`。如果设置了 Compose 项目名，请通过 `docker compose config --volumes` 和 `docker volume ls` 核对实际卷名。

   ```bash
   docker compose config --quiet
   docker compose pull
   docker compose create --no-build
   ```

4. 在旧目录执行 `docker compose stop h3-video`，备份整个旧卷和配置文件。下例适用于 Linux 本机 Docker 命名卷，将卷名替换为第一步确认的实际名称。先确认新卷为空，再从只读旧卷复制，最后逐文件比对。任何一步报错都应先停止升级。

   ```bash
   set -e
   old=h3-video_h3data
   new=boundless-canvas_data
   docker volume inspect "$old" "$new" >/dev/null
   docker run --rm --network none \
     --mount "type=volume,src=$old,dst=/old,readonly" \
     --mount "type=volume,src=$new,dst=/new" \
     ghcr.io/zi-fei-yu-2020/boundless-canvas:0.1.0 \
     sh -ec 'test -f /old/secret.key && test -z "$(ls -A /new)" || exit 1
             cp -a /old/. /new/
             diff -qr /old /new'
   ```

5. 在新目录运行 `docker compose up -d --no-build --wait`。检查 `/health`，登录核对作品、画布和接口。为便于回退，保留已停止的旧服务和旧卷。若要回退，先停止新服务并备份新卷，再回旧目录执行 `docker compose start h3-video`。切换后写入新卷的数据不会自动同步到旧卷。

已有 systemd 部署可沿用原来的用户、目录和服务名。环境变量仍使用 `H3_*` 前缀。

## Docker Compose

以下命令在仓库根目录执行。已有配置的实例直接从第 2 步开始。

1. 准备配置文件和环境变量。复制后请将 `config.json` 中的 `password` 改为 8 到 128 位的管理员密码。

   ```bash
   cp deploy/gateway_config.example.json config.json
   cp deploy/compose.env.example .env
   ```

   用浏览器直接打开 `http://` 时，`.env` 里要保留 `H3_INSECURE_COOKIE=1`。放到 HTTPS 域名后面以后，删掉这一项。

2. 启动。镜像在代码推到 `main` 时自动发布到 GitHub，镜像名为 `ghcr.io/zi-fei-yu-2020/boundless-canvas`，从 `v0.1.0` 起自动递增补丁版本，`latest` 指向最新一版。服务器直接拉，不用自己构建：

   ```bash
   docker compose pull
   docker compose up -d --no-build
   ```

   打开 http://127.0.0.1:18117 。默认项目的数据在 `boundless-canvas_data` 卷里，共享供应商和文字、图片模型保存在 `shared-models.json`，共享视频接口保存在 `channels.json`。个人接口和默认选择加密保存在 `personal-channels.json`，自动生成的加密密钥在 `personal.key`。迁移时请完整保留数据卷，限制访问权限，能读取这两个文件的人可以解密配置。重置用户密码后，用户需要重新设置个人接口和默认选择。要固定某一版时，在 `.env` 中加入 `CANVAS_VERSION=1.0.0`，版本号不带 `v`。

3. 登录后在「管理 → 共享供应商与模型」填写接口地址和密钥，从自动读取的目录选择模型。再点「＋ 模型」可继续添加，特殊接口可展开「高级设置」手动调整。文字和图片需使用公网 HTTPS 地址，共享视频也支持自建 HTTP 服务。

4. 在「共享默认模型」中按用途选择默认模型，然后到「用户管理」按需设置新用户默认权限或为已有用户批量授权。如需允许用户添加自己的公网 HTTPS 接口，再开启「允许用户自配接口」。

5. 前面有自己的域名时，用宿主机上的 Caddy 反代 `127.0.0.1:18117`，示例见 `Caddyfile.example`。

代码推到 `main` 后，等 GitHub 上的「发布镜像」跑完，再到服务器执行 `docker compose pull && docker compose up -d --no-build`。只改 `config.json` 不用拉镜像，大约 1 秒内生效。本机没有那份镜像时，`docker compose up -d --build` 仍会在本地构建。

## 装到 Ubuntu 上

下面的命令在仓库根目录执行。路径可以自己改。

1. 建用户和目录，把 `src/` 里的内容放到 `/opt/boundless-canvas/app`：

   ```bash
   sudo useradd --system --home-dir /var/lib/boundless-canvas --shell /usr/sbin/nologin canvas
   sudo mkdir -p /opt/boundless-canvas /etc/boundless-canvas
   sudo cp -r src /opt/boundless-canvas/app
   sudo install -d -o canvas -g canvas -m 700 /var/lib/boundless-canvas /var/lib/boundless-canvas/site
   sudo python3 -m venv /opt/boundless-canvas/venv
   sudo /opt/boundless-canvas/venv/bin/pip install -r requirements.txt
   ```

2. 准备配置文件。复制后请将 `/etc/boundless-canvas/config.json` 中的 `password` 改为 8 到 128 位的管理员密码。

   ```bash
   sudo cp deploy/gateway_config.example.json /etc/boundless-canvas/config.json
   sudo cp deploy/boundless-canvas.env.example /etc/boundless-canvas/boundless-canvas.env
   sudo chown root:canvas /etc/boundless-canvas/*
   sudo chmod 640 /etc/boundless-canvas/*
   ```

3. 把 `deploy/boundless-canvas.service.example` 放到 `/etc/systemd/system/boundless-canvas.service`，然后：

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now boundless-canvas
   ```

4. 参考 `deploy/Caddyfile.example` 配好域名和 HTTPS。网站默认只在 HTTPS 下能登录。

## 公网首帧

墨行 `minimax-h3-std` 和 `minimax-h3-turbo` 添加图片、视频或音频时需要从公网 HTTPS 地址读取素材。仅使用文字时无需素材链接。通过站点域名访问时，服务使用与请求 Host 匹配的浏览器 HTTPS 来源。若反向代理改写 Host，或操作页面使用内网地址，在部署环境设置 `CANVAS_PUBLIC_URL=https://video.example.com` 并重建容器，替换为实际可访问的站点域名。若没有公网域名，可使用支持内嵌首帧的 `MiniMax-H3`。

反向代理需要允许服务商通过 GET 或 HEAD 访问 `/api/media-frame/<随机令牌>.<扩展名>`，包括 jpg、mp4、mp3、m4a 和 wav。每个链接只允许读取一个文件，任务结束、取消、进程重启或超过 30 分钟后失效。持有链接的人在有效期内可以读取对应素材。请关闭该路径的缓存，避免在访问日志中记录完整链接。其他素材和作品仍需登录。

生成请求的上传总量限制为 30 MB，反向代理可设置 32 MB 以容纳表单开销。上传的素材会跟随任务保存在数据卷中，方便重试和修改。删除任务时同时删除其输入副本。

## 视频接口和任务

网站使用所选供应商的接口。自动识别会读取模型目录或站点能力说明。部分视频网关和任务式站点的能力会定期刷新，可用路径和能力记录保存在数据卷的 `abilities.json`。自动模式下，服务商明确表示路径不匹配时会尝试其他兼容协议。任务式站点通过 `/api/v1/jobs` 生成视频，只写文字时可能先调用该站的画图接口生成首帧，额外消耗画图额度。

从 v2.0.12 升级到 v2.0.13 时，请等生成和导出任务完成后再停服。图片任务记录保存在 `drawings.json`。关闭浏览器不会打断后台生图，但服务重启时未完成的图片任务需要先核对作品和服务商记录，再决定是否重新提交。

使用内置页面配置模型的用户无需手动迁移。自行调用旧版配置接口的脚本需要更新请求路径和请求体。

| 用途 | 已移除的旧入口 | 新入口 |
|---|---|---|
| 管理共享配置 | `/api/admin/channels`、`/api/admin/models`、`/api/admin/shared-models` 及其子路径 | 读取 `GET /api/admin/directory`，通过 `/api/admin/suppliers/{action}` 和 `/api/admin/directory/{action}` 管理供应商和模型 |
| 管理个人配置 | `/api/my-config`、`/api/my-config/models`、`/api/my-config/test`、`/api/my-config/delete`、`GET /api/my-config/connections` | 读取 `GET /api/my-config/state`，通过 `/api/my-config/suppliers/{action}` 和 `/api/my-config/connections/{action}` 管理供应商和模型 |

- 生成请求发出前可以取消。发出后不能取消，也不退当天额度，因为对方可能已经受理并扣费。
- 对方接了单但本站没取到成片时，作品上会出现「重新取片」，用原任务号再取一次，不另外下单。原接口改过地址或密钥后不再提供。
- 批量生成同一个人最多同时进行 3 项，其余按镜头顺序依次发出；确认后 12 小时内可以继续衔接镜头。
- 同一画布的同一条时间线只保留最新一次导出的成片，删除画布时成片一并删除。已取消任务的图片 7 天后清理。

数据卷还包含用量账本 `usage.sqlite3`。若更新共享配置时服务意外中断，请保留 `shared-update.json`，服务重启时会继续写入。备份或迁移时请停写并保留完整数据卷。

## 测试

```bash
pip install -r requirements.lock pytest httpx
python -m pytest tests -q
```
