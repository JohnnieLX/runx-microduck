# 出包与发布工具链

鸭子只装我们自己签的包。这套脚本把「跟上游 → 冻结两棵树 → 自签 → 发布 → 验签 → 升级/回滚」
串成可重复的命令，不靠手工操作。

| 脚本 | 作用 |
|---|---|
| `release.sh` | 一条命令出包：fetch → 双源 archive → `build_package.py` → `minisign -V` → `dist/<version>/` |
| `publish-github.sh` | 把 `dist/<version>/` 的正式包发布到我们自己的 GitHub Release；默认 dry-run |
| `drift.sh` | 上游漂移报告：上游本次改动 ∩ 我们的补丁面（`patchset.txt`），有交集就要求人工合并 |
| `publish.sh` | 把包放进板端 catalog 并让引擎验签；`--apply` 才会真的升级 |
| `install-health.sh` | 给板端健康探针打「按语音模式判定」补丁（**刷机后必须重跑**） |
| `engine_call.py` | 最小 IPC 客户端，避免在 shell 里拼 JSON |
| `patchset.txt` | 我们有意偏离上游的文件清单，`drift.sh` 用它算交集 |

## 一次典型发布

```bash
export DUCK_SUDO_PASS='...'          # 或交互输入

./drift.sh                            # 1. 看上游有没有动我们的补丁面
./release.sh                          # 2. 出包（默认 studio=studio-runx、duck-echo=our-fork）
./publish-github.sh 2026.1128.3       # 3. dry-run 检查 GitHub Release 命令
./publish-github.sh 2026.1128.3 --execute  # 4. 由操作者确认后创建 Release
./publish.sh 2026.1128.3              # 5. 上板让引擎验签（不动系统）
./publish.sh 2026.1128.3 --apply      # 6. 真升级（含健康门，失败自动回滚）
```

回滚：

```bash
ssh radxa@duck 'sudo python3 /tmp/engine_call.py update.rollback component=software'
```

## 三条不能破的约定

**1. 版本号只能三段纯数字。**
`package.py` 的 `_VERSION` 允许 `-`/`+`，但 `control.py` 的 `choose_release` 明确跳过带
`-`/`+` 的版本。所以用 `<年>.<月日4位>.<当日序号>`，例如 `2026.1128.1`。
上游基线、studio/voice 的 commit 写进 changelog，不要塞进版本号。

**2. 信任锚只有一个。**
板上 `/etc/microduck-updater/trusted_keys/` 只放 `runx.pub`。私钥在
`~/RunxProject/keys/microduck/runx-signing.key`，**不进仓库、不上板**，必须离线备份。
丢了就签不出能被自己板子接受的包。

**3. 双源冻结：Studio 在 `studio-runx`，duck-echo 在 `our-fork`。**

| 分支 | 放什么 | 怎么跟上游 |
|---|---|---|
| `our-fork` | duck-echo、updater 工具链、文档 | 定期 `git merge origin/master` |
| `studio-runx` | Studio 的全部定制（基于官方 master） | `git merge origin/master` 只影响 Studio 内部，不碰 `our-fork` |

把 Studio 单独放一条分支，是为了不再重演「Studio 移出仓库 → 每次同步 43 个 modify/delete」。
`release.sh` 默认 `--studio-ref studio-runx`；分支不存在时回落到 `origin/master` 并提示，
显式传了不存在的 ref 则直接报错。

两个 revision 不同时，`suite-version.json` 会多记一个 `studio_revision`，provenance 可查。

## 刷机后必做

健康探针在 `/usr/local/lib/microduck-updater/health.py`，**位于版本树之外，换包不会替换它**。
新板子必须先跑一次：

```bash
./install-health.sh
```

它做两件事：让 `voice_ready` / `resources` 只在本地语音模式下才强制；给探针 30 秒启动窗口。
不改这两处，任何包都会在健康门被判失败并回滚（换版本树后 Studio 要 5–10 秒才监听 8000）。

## 已知限制

- `2026.10.30` 那棵树在我们接手前就已经 `app.js` 哈希不一致，**不是合法回滚目标**；
  回滚只在两次自签发布之间可验证。
- `/opt/duck-echo` 是早期 SSH 直装的残留。现在的单元指向
  `/opt/microduck/software/current/duck-echo`，那份已经没人读，留着只作对照。
- `release.sh` 默认会 `git fetch`，上游随时可能前进；要可复现就显式钉 `--studio-ref <sha>`。
