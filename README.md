<div align="center">

![无界画布 · Boundless Canvas｜让创意，不止于边界。](docs/assets/boundless-canvas.jpg)

# 无界画布 · Boundless Canvas

**可以自己部署的 AI 影像创作平台**<br>
从一句创意到剧本、分镜、图片和视频，最后连播并导出成片

[![最新版本](https://img.shields.io/github/v/release/zi-fei-yu-2020/boundless-canvas?label=版本&color=16302c)](https://github.com/zi-fei-yu-2020/boundless-canvas/releases)
[![开源协议 MIT](https://img.shields.io/badge/协议-MIT-d73f17)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776ab?logo=python&logoColor=white)](#windows-本地预览)
[![Docker 镜像](https://img.shields.io/badge/Docker-ghcr.io-2496ed?logo=docker&logoColor=white)](#docker-compose)

[快速开始](#快速开始) · [使用指南](#使用指南) · [我的配置](#我的配置) · [管理后台](#管理后台) · [部署指南](deploy/README.md) · [版本发布](https://github.com/zi-fei-yu-2020/boundless-canvas/releases) · [开源协议](#开源协议)

</div>

## 功能一览

| 功能 | 能做什么 |
|---|---|
| **视频创作** | 按模型支持的方式，从文字、首尾帧或参考素材生成视频，支持续拍、重做和搜索作品 |
| **图片创作** | 文生图、图生图、局部重绘、扩图、去背景和放大 |
| **自由画布** | 用节点组织图片和视频，取尾帧接着拍，连成一条故事 |
| **分镜工作台** | 从创意或剧本拆镜，批量生成首帧和视频，逐镜选片后导出 |
| **素材库** | 保存角色和场景设定，在不同画布里重复使用 |
| **模型配置** | 文字、图片和视频分别选择管理员共享接口或个人接口 |
| **管理后台** | 用户授权、每日额度与预算、用量明细和全站任务 |

填写接口地址和密钥，选择模型，系统自动匹配文字、图片和视频的调用方式。支持墨行媒体任务、MiniMax H3 网关、JSON 视频任务、Grok Imagine 和 Seedance 方舟。

录屏中的两段列车视频由 MiniMax H3 Time 生成。

## 完整操作录屏

https://github.com/user-attachments/assets/f8628ac0-dbfe-48d3-bb9a-ca83527ce2eb

全长 13 分 29 秒，无声。录屏保留了旧版界面，下方截图来自当前版本。

- **跳到章节**：[00:51 创作页生成](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4#t=51) · [05:42 用户管理](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4#t=342) · [07:08 个人接口与画布续拍](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4#t=428)
- **其他方式**：[在浏览器中单独播放](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4) · [下载原画质 WebM（约 76 MB）](https://raw.githubusercontent.com/zi-fei-yu-2020/boundless-canvas/a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.webm)

<details>
<summary><b>展开完整目录</b></summary>

- [快速开始](#快速开始)：[Windows 本地预览](#windows-本地预览) · [Docker Compose](#docker-compose)
- [使用指南](#使用指南)：[登录与注册](#登录与注册) · [创作页](#创作页) · [画布续拍](#画布续拍) · [分镜工作台](#分镜工作台)
- [我的配置](#我的配置)：[添加个人接口](#添加个人接口) · [支持的协议](#支持的协议) · [管理员关闭自配后](#管理员关闭自配后)
- [管理后台](#管理后台)：[用户管理](#用户管理) · [手机管理](#手机管理)
- [生成参数与费用](#生成参数与费用)
- [视频接口对接](#视频接口对接)
- [开发与发布](#开发与发布)
- [开源协议](#开源协议)

</details>

## 快速开始

> [!IMPORTANT]
> **升级到 v2.0.0 前，请先停服并备份整个数据卷和部署配置。** 首次启动会加密共享视频接口密钥，回退到旧版需要恢复升级前的备份。端口默认只绑定本机，详见[升级与备份说明](deploy/README.md#从旧版升级)。

首次安装可直接克隆仓库，再选择下面一种方式启动。

| 方式 | 适合 | 默认地址 |
|---|---|---|
| [Windows 本地预览](#windows-本地预览) | 在自己电脑上试用或开发 | `http://127.0.0.1:18017` |
| [Docker Compose](#docker-compose) | 长期运行或部署到服务器 | `http://127.0.0.1:18117` |

```sh
git clone https://github.com/zi-fei-yu-2020/boundless-canvas.git
cd boundless-canvas
```

### Windows 本地预览

安装 Python 3.12 和 Python 启动器后，在项目根目录打开 PowerShell，运行以下命令。

```powershell
powershell -ExecutionPolicy Bypass -File .\run_local.ps1
```

首次启动会创建虚拟环境并安装依赖，完成后在浏览器中打开 <http://127.0.0.1:18017>。

测试用户名和随机密码保存在 `work/local/config.json` 中。标有 `"admin": true` 的账号可以进入管理后台。

### Docker Compose

1. 在项目根目录复制配置。已有配置时跳过这一步，保留原有的 `.env` 和 `config.json`。

   ```sh
   cp deploy/compose.env.example .env
   cp deploy/gateway_config.example.json config.json
   ```

2. **修改 `config.json` 中的管理员密码**，长度为 8 到 128 个字符。示例密码无法启动服务。

3. 拉取镜像并启动。

   ```sh
   docker compose pull
   docker compose up -d --no-build
   ```

4. 在浏览器中打开 <http://127.0.0.1:18117>，使用 `config.json` 中的用户名和密码登录。

公网部署、HTTPS、数据卷备份和升级步骤见 [部署指南](deploy/README.md)。

> [!NOTE]
> 本地和容器部署都通过接口调用生成模型。未配置时可浏览已有作品、导入素材和编辑画布。配置后提交真实任务可能产生费用。

## 使用指南

### 登录与注册

使用用户名和密码登录。点击密码框右侧的眼睛图标即可查看或隐藏密码。

![电脑端登录页，密码框右侧有眼睛图标](docs/screenshots/sign-in.png)

默认开放注册，无需邀请码。注册后会进入「我的配置」。新注册的用户默认没有共享接口权限。

<details>
<summary>查看手机注册页</summary>

<p align="center">
  <img src="docs/screenshots/register-mobile.png" width="300" alt="手机注册页，填写用户名和密码后注册并登录">
</p>

</details>

### 创作页

视频和图片各自保留草稿。点「素材库」右侧的「清空」并确认，即可移除当前草稿中的图片和文字。模型和生成参数会保留，已提交的任务和已有作品不受影响。

#### 视频创作

选好视频模型，写下动作、运镜和声音要求。支持文生视频的模型可以直接生成。放一张图默认作为首帧，放两张图优先作为首尾帧，也可改为参考图。添加更多图片、视频或音频时，系统根据素材判断参考方式。生成完成后会打开暂停的预览，素材和提示词可以继续修改。

用不了当前素材时，页面会说明原因，并列出已授权且兼容的模型供你选择。切换前会保留素材。不同供应商的能力和费用可能不同，提交生成前请留意付费账户。视频素材支持 MP4，音频支持 MP3、M4A 和 WAV。一次上传的素材合计最多 30 MB。

空闲时，「作品回顾」会展示当前页可播放的作品，可以换一个预览，也可以点「改一改」复用首帧和提示词。没有可播放作品时会展示可直接套用的示例。

![视频创作页，左侧以海边电车为首帧，右侧显示作品回顾、六条视频和底部分页](docs/screenshots/create.png)

<details>
<summary>查看手机端作品列表</summary>

<p align="center">
  <img src="docs/screenshots/create-mobile.png" width="320" alt="手机创作页，作品每行三条，每页六条，底部翻页">
</p>

</details>

#### 图片创作

切换到「图片」，选择模型，直接写描述即可文生图。添加一张原图后进入图生图，再加参考图就进入多图编辑。可以连续提交不同的图片任务，刷新页面后仍能在「正在做」查看进度。图片编辑器支持局部重绘、扩图、去背景和本地放大。打开图片后，点「用作视频首帧」即可转到视频创作。

![图片作品中的海岸电车分镜、纸船局部重绘、扩图和去背景结果](docs/screenshots/images.png)

<details>
<summary>查看图生图和素材库</summary>

为原图添加傍晚的蓝紫色天空和桥上的灯光。新版本保存后仍能查看原图。

![以白天的纸船为参考图，生成夜景版本](docs/screenshots/image-edit.png)

将参考图和文字存为场景设定，后续镜头就能继续使用。修改设定时，已经放进画布的版本会保留。

![素材库中的晨雾石桥场景，包含参考图、设定和加入画布入口](docs/screenshots/library.png)

</details>

### 画布续拍

1. **放入首帧**：在电脑上打开画布，用「加图片」导入首帧，或点「加作品」放入已有视频。
2. **生成视频**：在文本节点点「生成视频」，或右键单击图片打开生成面板。用「添加素材」补充尾帧或参考素材。双击图片预览。
3. **接着拍**：选中视频，点「接着拍」提取尾帧。也可以在预览中暂停，指定从哪一帧开始续拍。
4. **连成故事**：选中喜欢的视频，点「加进故事」，在下方拖动片段调整顺序。点「连起来看」预览，再点「导出成一条」。

手机上只能查看和连播。

![自由画布中两段纸船视频由中间的尾帧衔接，自由故事条已导出两段视频](docs/screenshots/board.png)

### 分镜工作台

从画布打开「剧本拆镜」，可以从一句创意开始，也可以导入 TXT 或 Markdown 剧本。设定目标时长和镜头数，确认剧本、素材清单和分镜草稿后，再追加到工作台。

![海岸电车的分镜草稿，三个镜头合计十八秒](docs/screenshots/script.png)

选中镜头后，可以编辑景别、运镜和声音，在项目或单镜设置中指定清晰度。点「预览生视频」可以为这一次生成调整清晰度并核对费用。单镜首次生成的图片或视频会自动采用，后续版本保留在候选区。每镜都选好后即可连播和导出，分镜时间线与自由故事条分别保存。

![海岸电车分镜工作台，左侧列出三镜，中间预览采用版，右侧编辑镜头，下方可下载成片](docs/screenshots/shots.png)

<details>
<summary>查看批量生成和尾帧衔接</summary>

「批量生成」可分别优化图片提示词、生成首帧和生成视频。先预览计划，核对模型、镜头数和费用，再确认执行。

下图中第 1、3 镜可以先做，第 2 镜需要接第 1 镜尾帧。第 1 镜做好后，在「批次记录」中点「收取、采用并接着生成」，第 2 镜会自动接着做。如果某镜明确失败，可只重试失败项。

![纸船三镜批量计划，第 2 镜等待第 1 镜尾帧](docs/screenshots/batch.png)

![纸船分镜时间线，已采用三镜，设定十八秒，实际片长十八点一三秒](docs/screenshots/shots-tail.png)

</details>

## 我的配置

登录后在「我的配置」选择默认出片方式。创作和画布里可以为单次任务切换。生成失败时，系统不会自动改用其他账户付费。

| 方式 | 使用条件 | 任务处理 |
|---|---|---|
| 共享接口 | 管理员配置并启用接口，给用户授权 | 直接提交，使用管理员的服务商账户 |
| 个人接口 | 管理员允许用户自配，用户保存自己的接口 | 直接提交，使用自己的服务商账户 |

- 两种方式都直接提交，不进站内队列。服务商可能限流。
- 视频额度按每 5 秒计 1 份，不满 5 秒向上取整。
- 管理员也可设置每日秒数、预算，以及个人接口是否计入站内额度。

「我的供应商」和「管理员共享」分区显示。点击供应商标题可收起或展开模型列表，浏览器会记住折叠状态。添加模型后，对应的供应商会自动展开。

### 添加个人接口

1. 在「我的配置」点「添加供应商」，填写公网 HTTPS 地址和 API 密钥。地址末尾可以带 `/v1` 或 `/`，名称留空时使用域名。
2. 保存后系统自动读取模型。搜索名称或按文字、图片、视频筛选，可以一次选中多个模型并保存。以后要添加模型，点供应商旁的「＋ 添加模型」。
3. 每种用途的第一个模型自动成为默认项。再添加时会保留原来的选择，勾选「设为默认模型」可以更换。视频模型支持按清晰度填写每秒单价，留空的档位沿用通用单价。

> [!TIP]
> 自动识别会读取服务商公布的模型和能力。目录不完整时可以手填模型 ID，必要时选择用途。自动模式下，服务商明确表示请求路径不存在时，系统会尝试其他已支持的协议并记住可用路径。提交后连接中断、无法确认是否受理时，请先核对服务商记录，避免重复付费。特殊中转仍可在「高级设置」指定协议和鉴权。

![电脑端我的配置，左侧选择默认模型，右侧按供应商管理文字、图片和视频模型](docs/screenshots/my-config.png)

编辑供应商时，密钥留空即可沿用现有密钥。只改路径（例如补上 `/v1`）可直接保存。更换域名、端口或协议时，页面会请你确认是否允许新地址使用原密钥。视频生成期间可以改名和调整单价，换连接或删除需等任务结束。删除供应商时，可以一次确认移除其密钥和全部模型，已有作品保留。

<details>
<summary>查看手机端配置</summary>

<p align="center">
  <img src="docs/screenshots/my-config-mobile.png" width="300" alt="手机端我的配置，默认模型下方是供应商列表">
  <img src="docs/screenshots/add-model-mobile.png" width="300" alt="添加模型弹窗，可搜索并按用途筛选模型">
</p>

</details>

### 支持的协议

- **文字**支持 Chat Completions、Responses、Anthropic Messages 和 Gemini 原生协议。需要看图时，请确认模型具备视觉能力并勾选。
- **图片**支持 Images、Gemini 原生、万相、对话式出图和任务式视频站的画图接口。Images 模型只需添加一次，系统根据输入自动调用 `/v1/images/generations` 或 `/v1/images/edits`。本站最多接收四张输入图（含原图），编辑能力取决于供应商与模型。局部重绘、扩图和去背景可在高级设置中按需开启。
- **视频**默认根据供应商和模型匹配。以下是「高级设置」中可手动指定的协议。

| 协议 | 地址和模型 | 图片输入 |
|---|---|---|
| Grok Imagine · xAI | 服务根地址或带 /v1 的地址，填写视频模型 ID | 官方部分模型支持文字、多图参考，1.5 支持首尾帧 |
| Seedance · 方舟 / ModelArk | 区域地址或带 /api/v3 的地址，填写模型 ID 或接入点 ID | 已识别的部分官方 2.x 型号支持文字、首尾帧和多模态参考，未知接入点保留首帧 |
| 媒体任务 · /v1/media/generations | 墨行的 `MiniMax-H3`、`minimax-h3-std`、`minimax-h3-turbo` | 按模型使用内嵌首帧或临时链接，Turbo 和 Standard 支持文字、首尾帧和多模态参考 |
| 视频任务 · /v1/videos JSON | 服务根地址或带 /v1 的地址，例 `minimax-h3-time` | 单张首帧，部分 Grok 中转可尝试文生视频 |
| 视频网关 / FastAI 视频网关 | 兼容素材上传和视频生成的网关 | 根据模型目录支持文字、首帧、首尾帧及图片、视频、音频参考 |
| 任务式视频站 · /api/v1/jobs | 填写站点地址，系统从能力说明生成 `h3-video` 和可用时的 `h3-draw` | 首帧、首尾帧和多图参考。只写文字时先画首帧，会额外占用服务商的画图额度 |
| 视频任务 · /v1/video/generations 和 OpenAI Videos 表单 | 填写服务根地址和模型 ID | 按模型支持文字或首帧 |
| 简易视频接口 | 与下方简易协议一致的自建服务 | 首帧和参考图 |

使用墨行时，地址填 `https://www.moxing.pro` 或 `https://www.moxing.pro/v1` 均可。选择 `MiniMax-H3` 可以直接传首帧。Standard 和 Turbo 添加素材时需要[公网 HTTPS 临时链接](deploy/README.md#公网首帧)，仅使用文字时无需对外提供素材。旧版已添加但提交报错的墨行 H3 模型，点「编辑」重新选择目录中的模型并保存即可。

<details>
<summary>JSON 视频任务的请求过程</summary>

JSON 视频任务通过 `POST /v1/videos` 发送 `input_reference` 和 `content` 中的首帧，按 `GET /v1/videos/{任务号}` 查询进度，完成后优先下载返回的视频链接。仅返回完成状态时，从 `/v1/videos/{任务号}/content` 下载。若服务商要求先上传素材再调用 `/v1/videos/generations`，请选择视频网关。Grok 和 Seedance 的原生协议使用各自的任务路径，服务商未列出接入点时可手填 ID。

</details>

### 管理员关闭自配后

普通用户只能使用已获授权的共享接口。如果原来默认使用个人接口，需要重新选择。已提交的任务继续执行，个人接口配置仍加密保存，重新开放后可继续使用。

![关闭个人接口后，普通用户可在已获授权的共享接口中选择](docs/screenshots/config-closed.png)

## 管理后台

在「管理 → 共享供应商与模型」中，管理员可以像使用「我的配置」一样管理全站共享模型。

1. 点击「添加供应商」，填写地址和密钥。供应商名称选填。
2. 在自动读取的目录里选择模型并保存。点「＋ 添加模型」可继续添加，各模型都能单独测试、编辑或停用。
3. 在「共享默认模型」中分别选择三类模型，可以来自不同供应商。用户已选的默认模型优先。
4. 在「用户管理」中按用途授权。普通用户只能使用获授权且已启用的共享模型，看不到共享密钥。

「测试」只检查连接和模型目录，不会提交生成任务。目录未列出某个模型时，仍可按服务商提供的 ID 尝试生成，实际调用可能收费。视频模型会单独显示最近一次成功出片的时间，更换连接或模型后重新记录。

「接口权限」里的「允许用户自配接口」默认关闭，开启后所有普通用户都可以添加个人接口。该开关不影响管理员自己的个人接口。

![管理概览，显示共享接口、个人接口开关和全站任务](docs/screenshots/admin-overview.png)

### 用户管理

进入「管理 → 用户管理」可以添加用户、搜索账号、筛选权限或关闭注册。关闭注册后，已有用户仍可登录，管理员也能继续添加账号。管理员身份在 `config.json` 中指定，网页上无法修改或删除管理员。

![用户管理页，包含注册开关、添加用户、搜索和权限筛选](docs/screenshots/users.png)

「新用户默认权限」用于自行注册和管理员新建的普通账号。共享文字、图片、视频初始均关闭。可按用途开放并设置每日额度和预算。视频每日份数初始取自 `limits.daily`，未配置时为 10，留空表示不限。保存默认权限不会修改已有用户。

- **应用到已有用户** 默认仅选未获任何共享授权的普通用户，也可指定全部普通用户或勾选的账号。确认后会覆盖共享权限、额度、预算和个人接口计入方式，账号启用状态保留。
- **批量修改** 可勾选本页或跨页全选筛选结果，按需授权、调整额度、启用或停用。未指定的字段保持原值。切换筛选或搜索条件会清空选择。
- **单独编辑** 可为指定用户设置例外。授权变更适用于新任务。

![编辑用户的密码、每日额度、共享接口权限](docs/screenshots/user-edit.png)

- **修改密码**：普通用户可在「我的配置」修改自己的密码，个人接口配置保留。
- **重置密码**：管理员重置密码会清除该用户的个人接口和默认选择。
- **停用账号**：会注销已有登录。
- **删除账号**：需等任务结束。删除后保留已有作品和画布，原用户名不能再次注册。
- **删除素材**：图片、角色和场景在素材库里删除，仍被画布或设定使用时会提示在哪里。

### 手机管理

<details>
<summary>查看手机端管理概览和用户管理</summary>

左图为管理概览，右图为用户管理。点击图片可以查看原图。

<p align="center">
  <img src="docs/screenshots/admin-mobile.png" width="44%" alt="手机管理概览，可管理供应商、设置共享默认模型和查看任务">
  <img src="docs/screenshots/users-mobile.png" width="44%" alt="手机用户管理，可设置注册开关并编辑用户">
</p>

</details>

## 生成参数与费用

- **时长和尺寸**：时长和分辨率取决于模型。支持指定画幅的模型可直接选择比例。其余模型按默认画幅或首帧构图生成，输出尺寸以生成结果为准。
- **费用**：页面金额为预估，实际扣费以服务商为准。
- **断线和重启**：断线后系统不会自动重复下单。已有服务商任务号时，重启后会继续查询结果。
- **取消和取片**：生成请求发出后不能取消。对方接了单但本站没取到成片时，点「重新取片」即可，不另外下单。

## 视频接口对接

以下路径由服务端向视频服务商请求。普通用户只需在「我的配置」中填写地址、密钥和模型。

<details>
<summary>视频网关协议、首帧与参考图请求示例</summary>

填写服务商提供的站点地址，例如 `https://www.fastaitoken.com`。程序会为该站点选择视频域名。读取模型能力后，先上传图片，再提交生成请求，最后按任务号查询进度。

```http
GET  {地址}/api/v1/models
POST {地址}/api/v1/uploads
POST {地址}/v1/videos/generations
GET  {地址}/v1/videos/{任务号}
```

单张首帧的示例请求如下，图片地址取自上传结果。

```json
{
  "model": "minimax-h3-time",
  "prompt": "镜头跟随红色列车穿过山谷",
  "images": ["https://example.com/first-frame.jpg"],
  "mode": "first_last_frame",
  "duration": 5,
  "ratio": "16:9",
  "resolution": "768p"
}
```

使用参考图时，模型需要支持 `omni`。将 `mode` 改为 `omni`，在 `images` 的首帧地址后依次追加参考图地址。网关的 `progress` 按 0 到 100 表示。

</details>

<details>
<summary>共享接口的简单协议和异步返回示例</summary>

管理员还可以配置简单协议的共享接口。默认通过 `Authorization: Bearer <密钥>` 认证，也可选 `X-API-Key`。

```http
POST {地址}/v1/videos
Content-Type: application/json
```

```json
{
  "model": "配置了模型名时才发送此字段",
  "prompt": "镜头跟随红色列车穿过山谷",
  "seconds": 5,
  "width": 1344,
  "height": 768,
  "seed": 1,
  "image": "首帧的 base64 字符串，不含 data: 前缀",
  "refs": ["参考图的 base64 字符串"]
}
```

服务商可以直接返回视频，也可以先返回任务号。异步任务通过 `GET {地址}/v1/videos/{任务号}` 查询。以下每行代表一次独立的响应。

```jsonl
{"id": "任务号"}
{"status": "queued", "progress": 0.4}
{"status": "succeeded", "video_url": "https://example.com/video.mp4"}
{"status": "failed", "error": "失败原因"}
```

`progress` 的范围是 0 到 1。成功状态支持 `succeeded`、`success`、`completed` 和 `done`，结果提供 `video_b64` 或 `video_url`。下载成片时仅对同源地址发送接口密钥。

测试连接时会查询一个不存在的任务，返回 404 和 JSON 表示接口可达，必要时还会检查 `GET {地址}/health`。

</details>

## 开发与发布

| 位置 | 内容 |
|---|---|
| [`src/`](src/) | 服务端。入口为 `gateway.py`，容器里先经过 `entry.py`，本地预览用 `dev_server.py` |
| `src/studio.py`、`src/routes_*.py` | 任务处理，以及按用途拆分的网页接口 |
| `src/suppliers.py`、`src/model_routes.py`、`src/providers.py` | 供应商管理、模型识别、文字和图片协议 |
| `src/channels.py`、`src/video_protocols.py` | 视频协议 |
| `src/boards.py`、`src/board_shots.py`、`src/shot_batches.py` | 画布、分镜和批次 |
| [`src/web/`](src/web/) | 前端页面，样式和脚本分别位于 `static/css/` 和 `static/js/` |
| [`tests/`](tests/) | 自动化测试 |
| [`docs/`](docs/) | [演示录像](docs/demo/)和[页面截图](docs/screenshots/) |
| `work/` | 本机配置和验证数据，不进入 Git 和 Docker 镜像。默认预览实例在 `work/local/`，可用 `H3_DEV_HOME` 指定独立实例 |

在仓库根目录运行测试，依赖安装见 [部署指南](deploy/README.md)。

```sh
python -m pytest tests -q
```

修改界面文案后，可用 [字体脚本](scripts/build_font.py) 更新字形。

每次推送到 `main`，[发布工作流](.github/workflows/image.yml) 会先运行测试和镜像冒烟检查，通过后构建 `ghcr.io/zi-fei-yu-2020/boundless-canvas` 镜像，递增版本号并更新 `latest`。在 [Releases](https://github.com/zi-fei-yu-2020/boundless-canvas/releases) 可以查看各版更新记录、镜像拉取命令和部署说明。

## 开源协议

本项目以 [MIT 协议](LICENSE) 开源。可以自由使用、修改、分发和商用，保留版权声明和协议全文即可。软件按原样提供，不附带任何担保。

以下内容不适用 MIT 协议：

- **界面字体**：思源黑体子集，使用 [SIL Open Font License 1.1](src/web/static/font/OFL.txt)。
- **第三方名称和标志**：FastAI、MiniMax、Grok、Seedance 等归各自权利人所有。

第三方依赖遵循各自的协议。通过接口生成的内容，使用权限以对应服务商的条款为准。
