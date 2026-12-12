# 官方同步、自研发版与 Studio 在线升级

本文描述 Microduck 软件更新链路的日常操作：从官方仓库同步、在本仓库维护自研改动、冻结出包、发布到自己的 GitHub Release，最后让 Studio 从自己的仓库检查并升级鸭子主板。

**边界**：本文只描述本地与 GitHub 发布流程。真实刷机、上板安装仍按现场操作规范执行；发布 Release 前必须由操作者确认。

## 1. 仓库与远端

当前工作区的远端命名与常见约定相反，先看清再操作：

| 用途 | 远端名 | 地址 | 默认分支 |
| --- | --- | --- | --- |
| 官方上游 | `origin` | `git@github.com:fanhao375/microduck-replica.git` | `master` |
| 自己的仓库 | `runx` | `ssh://git@ssh.github.com:443/JohnnieLX/runx-microduck.git` | `our-fork` |

`JohnnieLX/runx-microduck` 是公开仓库，Studio 未认证访问 GitHub API 也能读取 Release。

如果希望远端名更直观，可以只在本机改名（不改远端）：

```bash
git remote rename origin upstream
git remote rename runx origin
git remote set-url origin git@github.com:JohnnieLX/runx-microduck.git
git remote set-url upstream git@github.com:fanhao375/microduck-replica.git
```

改名会写入共享的 `.git/config`，影响原工作区。执行前先确认；本文后续命令仍按“上游 `origin`、自己的 `runx`”写法。

## 2. 分支策略

| 分支 | 作用 | 规则 |
| --- | --- | --- |
| `master` | 官方上游镜像 | 只从 `origin/master` 快进同步，不直接提交自研改动 |
| `our-fork` | 自己的稳定默认分支 | 自研改动合入这里；`JohnnieLX/runx-microduck` 的默认分支 |
| `studio-runx` | Studio 定制分支 | 只放 Studio/网页侧改动，供 `release.sh --studio-ref studio-runx` 冻结 |
| `studio-1212` | 面向鸭子主板的 Studio 冻结分支 | 包含配套驱动/识别模型/服务声明，发布前必须冻结 |
| `updater-release-chain` 等 | 功能分支 | 从 `our-fork` 切出，完成后合回 |

推荐流向：

```text
origin/master ──fetch/rebase──> our-fork ──合入──> 功能分支
                                   │
                                   ├──> studio-runx / studio-1212（Studio 侧）
                                   │
                                   └──> release.sh（冻结 + 签名 + 出包）
```

同步官方：

```bash
git fetch origin master
git switch our-fork
git rebase origin/master        # 或 git merge --no-ff origin/master
git push runx our-fork          # 需要操作者授权
```

冲突处理原则：

1. 先判断冲突属于官方修复还是自研改动。官方文件优先跟随上游，自研逻辑单独提交，避免把两类改动混在一个冲突里。
2. `software/updater/control.py`、`service.py`、`bootstrap.py` 的本地行为改动（硬件预检、恢复超时、发布源）必须保留，并重新跑测试。
3. Studio 侧冲突在 `studio-runx` / `studio-1212` 上解决，不把 Studio 代码合进 `our-fork` 的 updater 目录。
4. 冲突解决后至少运行 `software/updater/tests/test_control.py` 与 `test_packages.py`；涉及出包再跑 `release.sh`。

## 3. 自研改动放在哪里

- 升级中控：`software/updater/`。唯一发布源在 `software/updater/repository.py`，不要在测试、fixture、脚本里另写仓库地址。
- Studio/网页：`studio-runx` 分支的 `software/studio/`，需要主板配套时用 `studio-1212`。
- 语音/duck-echo：`our-fork` 的 `software/duck-echo/`。
- 训练：`software/training/`，不进入软件升级包。
- 原生程序（robotd/padd/mediad/识别模型/服务）：不放进 Git；通过 `build_package.py --native-*` 显式传入审核过的文件。

**升级中控不在软件包里。** `<version>.software-update.tar` 只替换 Studio、duck-echo 和显式传入的原生配套；`control.py`、`service.py`、`bootstrap.py` 位于基础镜像的 `/usr/local/lib/microduck-updater/`，不会随在线升级更新。升级链路的修复要真正上板，必须重建基础镜像（或在维护窗口用 bootstrap 重装中控），不能只发一个普通软件包。

## 4. 本地出包

前置：

```bash
command -v minisign
command -v zstd
ls ~/RunxProject/keys/microduck/runx-signing.key
```

只出软件包（不含原生配套）：

```bash
./software/updater/tools/release.sh \
  --skip-fetch \
  --version 2026.1212.5 \
  --ref our-fork \
  --studio-ref studio-runx
```

出含配套驱动的包时必须显式给审核过的输入：

```bash
./software/updater/tools/release.sh \
  --skip-fetch \
  --version 2026.1212.5 \
  --ref our-fork \
  --studio-ref studio-1212 \
  --native-robotd /path/to/reviewed/robotd \
  --native-padd /path/to/reviewed/padd \
  --native-mediad /path/to/reviewed/mediad \
  --native-detectors /path/to/reviewed/detectors \
  --native-services /path/to/reviewed/services
```

`release.sh` 会把以上参数原样传给 `build_package.py`。冻结的 `controller_bundle.py` 声明了哪些成员，就必须给齐哪些；少给会明确失败，不会静默出半包。

产物在 `dist/<version>/`：

- `<version>.software-update.tar`：Studio 在线升级唯一需要的资产（外层包，内含清单、制品和两份签名）
- `<version>.manifest.json` 及其 `.minisig`
- `<version>.tar.zst` 及其 `.minisig`

发布前可本地检查（外层包由引擎解包后验签；可手工核对其中两份签名文件）：

```bash
minisign -V -p ~/RunxProject/keys/microduck/runx-signing.pub \
  -m dist/<version>/<version>.manifest.json
minisign -V -p ~/RunxProject/keys/microduck/runx-signing.pub \
  -m dist/<version>/<version>.tar.zst
```

## 5. 发布到自己的 GitHub Release

先 dry-run：

```bash
./software/updater/tools/publish-github.sh 2026.1212.5
```

脚本会：

- 从 `repository.py` 读取 `JohnnieLX/runx-microduck`；
- 检查 `gh auth status`、资产大小和文件是否存在；
- 生成固定 tag：`microduck-software-v<version>`；
- 默认只打印命令，不写远端。

确认后由操作者执行：

```bash
./software/updater/tools/publish-github.sh 2026.1212.5 --execute
```

它会创建**非 draft、非 prerelease** 的 Release，并且只上传 `<version>.software-update.tar`。不要手工附加其他同名/旧版本资产，否则 Studio 的固定地址/大小校验会拒绝。

如果 Release 已存在，脚本会拒绝覆盖，请换版本号。

### 签名密钥与信任锚

鸭子板只信任 `/etc/microduck-updater/trusted_keys/` 下的 `runx.pub`（minisign key id `35B2EBBF854FC0CF`），对应私钥是 `~/RunxProject/keys/microduck/runx-signing.key`。常规软件升级不替换这个信任锚。

仓库里的 `software/updater/release.pub` 是上游的发布公钥（key id `C659B022422F1A7B`），**不要**把它当作我们的签名公钥，也不要用它给我们的镜像/包做 bootstrap。`release.sh` 默认使用 `runx-signing.key/.pub`；如需覆盖，用 `RUNX_SIGNING_KEY` / `RUNX_PUBLIC_KEY` 指向同一对密钥。

可以用上一次正式发布核对当前密钥链：

```bash
curl -fL -o /tmp/2026.1212.4.software-update.tar \
  https://github.com/JohnnieLX/runx-microduck/releases/download/microduck-software-v2026.1212.4/2026.1212.4.software-update.tar
mkdir -p /tmp/keycheck && tar xf /tmp/2026.1212.4.software-update.tar -C /tmp/keycheck \
  2026.1212.4.manifest.json 2026.1212.4.manifest.json.minisig
minisign -V -p ~/RunxProject/keys/microduck/runx-signing.pub \
  -m /tmp/keycheck/2026.1212.4.manifest.json \
  -x /tmp/keycheck/2026.1212.4.manifest.json.minisig
```

应显示 `Signature and comment signature verified`。如果验签失败，先停下核对密钥，不要发布。

## 6. Studio 如何拿到最新版本

Studio 的在线升级链路：

1. 请求 `https://api.github.com/repos/JohnnieLX/runx-microduck/releases?per_page=100`。
2. 只接受 tag 前缀 `microduck-software-v` 且版本是正式 SemVer 的 Release。
3. 只接受唯一资产名 `<version>.software-update.tar`，且其
   `browser_download_url` 必须等于
   `https://github.com/JohnnieLX/runx-microduck/releases/download/<tag>/<name>`。
4. 按版本号选最大者；列表响应省略 assets 时，只对最多三个匹配 Release 补详情。
5. 下载后校验外层大小、解包、验签、引擎 dry-run、健康门，再原子切换。

本地验证发布源：

```bash
cd software/updater
python3 - <<'PY'
import tempfile
from control import Controller, choose_release
with tempfile.TemporaryDirectory() as tmp:
    c = Controller(tmp, engine=object(), preflight=lambda: None, catalog=lambda: [])
    pick = choose_release(c.remote_catalog())
    print(pick and (pick['version'], pick['size'], pick['url']))
PY
```

应看到最新正式版本、正数大小和 `JohnnieLX/runx-microduck` 的固定下载地址。

## 7. 升级前置安全门

`software/updater/control.py` 的 `preflight()` 默认执行保守硬件门：

- 两次间隔约 300 ms 的 `robot.busStatus` 快照都必须是 `mode=motion`、`phase=control`；
- `policy_enabled` / `policy_motion_enabled` 必须为 false；
- `fresh_sample`、`all_joints_fresh` 必须为 true；
- 15 个关节反馈必须齐全、`feedback_fresh=true`、采样年龄 ≤250 ms、速度 ≤0.08 rad/s；
- 两次快照同一关节位置变化 ≤0.02 rad；
- `home_recovery`、`torque_off_pending` 不能为 true；
- 扭矩已确认时必须 `homed=true`；
- 电池电压 ≥7.0 V 且电量 ≥25%。

台架设备如果无法上报电池，可在 `/etc/microduck-updater/control.json` 中显式关闭：

```json
{"hardware_preflight": false}
```

这是运行配置，不要改代码默认值。关闭后只保留策略空闲、磁盘和 Studio/语音就绪检查。

## 8. 恢复与故障处理

控制器重启后不会猜测升级成功，只读取 updaterd 的持久 `last_attempt` 并对账。`recover()` 现在：

- 指数退避轮询引擎；
- 默认 90 秒超时；
- 只有确认引擎回到 `idle` 并完成对账后，才清除 `installing` 标记和释放运动锁；
- 超时则保留安装标记、运动锁和控制器忙状态，必须重启更新服务后重新核对。

看到“等待升级引擎终态超时”时，不要反复点升级。先确认引擎状态和已安装版本，再重启服务。

## 9. 当前还缺什么

- `publish-github.sh` 已提供，但尚未在本任务中执行任何 GitHub 写入；首次发布需要操作者授权。
- 本轮的 `control.py` / `service.py` / `bootstrap.py` 修复不在 `.software-update.tar` 内。要让它们上板，需要重建并重刷基础镜像，或在维护窗口单独更新 `/usr/local/lib/microduck-updater/`；普通在线升级只覆盖 Studio、duck-echo 和原生配套。
- `software/image/refresh1104/build.py` 仍钉死上游 1104 镜像的信任公钥（`release.pub`，key id `C659B022422F1A7B`），不能直接用它校验/烘焙我们 runx 密钥签的包。做我们自己的基础镜像时，必须把 `runx.pub` 作为信任锚并重新核验，不能沿用这个常量。
- 原生配套文件（robotd/padd/mediad/识别模型/服务）不在本机 Git 工作区，`studio-1212` 的完整配套包需要在有审核产物的机器上出包。
- 原工作区 `microduck-replica` 还有未提交改动（training、`health_patch.py`、`duck-brain`），本次改动在独立 worktree `microduck-replica-work` 的 `updater-release-chain` 分支，未覆盖原目录。
