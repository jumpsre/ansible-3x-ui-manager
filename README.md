# 用 Ansible 批量管理 3x-ui

适用于已经安装 3x-ui、由 systemd 管理服务的 Linux 节点。原有 `manage.yml` 默认逐台读取状态。该剧本只有显式指定 `xui_action=start`、`stop` 或 `restart` 才会变更服务。服务管理剧本不修改开机启动项、面板配置或数据库。独立的 `config.yml` 默认读取配置，可显式导出、检查订阅或强制直连 IPv4。两个剧本都不安装或升级软件。

## 快速开始

在仓库根目录运行。控制端可用 Linux 或 macOS，需要 OpenSSH 和 Ansible。以下使用本地验证过的 Python 3.11.11 与 ansible-core 2.19.15，无需额外 collection。已有环境可直接激活，例如 `pyenv activate ansible-virtual-env-3.11.11`。新建环境可执行以下命令。

```sh
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install 'ansible-core==2.19.15'
ansible-playbook --version
```

先离线检查。下面的命令不连接清单中的主机。

```sh
ansible-playbook -i inventory/example.yml manage.yml --syntax-check
ansible-inventory -i inventory/example.yml --graph
ansible-playbook -i inventory/example.yml manage.yml --limit stable --list-hosts
python tests/smoke.py
```

目标机需要可通过 SSH 登录，具备兼容所选 Ansible 版本的 Python 3（建议 3.11），且 PATH 中有可访问系统服务管理器的 `systemctl`。请先准备自己的清单。

```sh
cp -n inventory/example.yml inventory/local.yml
vi inventory/local.yml
ansible-inventory -i inventory/local.yml --graph
ansible-playbook -i inventory/local.yml manage.yml --limit canary --list-hosts
```

- 把示例文档地址和 `deploy` 换成实际地址和登录用户。父组 `xui` 下的 `canary` 与 `stable` 分别用于试运行和其余节点。删除不需要的主机，避免多个别名指向同一台机器。
- 逐台核对服务名，特别是示例中 `ui03` 的自定义值。默认 `x-ui`，可以在组或主机设置 `xui_service`，也可以用 `-e xui_service=x-ui.service` 覆盖所有选中节点。支持字母、数字、下划线开头，后续还可用连字符和 @，可带 `.service` 后缀。
- 通过可信渠道核对每台机器的 SSH 主机密钥指纹，首次 SSH 登录确认后写入 known_hosts。保留仓库的主机密钥检查，避免环境变量或 SSH 配置将其关闭。
- 优先用 ssh-agent，或加 `--private-key ~/.ssh/id_ed25519`。默认不提权。变更示例使用 `-b -K` 通过 sudo 提权并交互输入密码，免密 sudo 删去 `-K`，已有足够权限可去掉两项。需要 SSH 密码时使用 `-k`。若各机密码不同，可用 Ansible Vault 加密对应变量并加 `--ask-vault-pass`。
- 仅使用可信的清单和额外变量。不要把密码、私钥、Vault 密码或面板令牌写入命令行、仓库或日志。本地清单默认被 Git 忽略，提交前仍需核对文件。工具无需面板登录凭据。

## 角色目录与复用

```text
manage.yml                         全量预检、服务分批、失败即停
config.yml                         配置操作的分批和失败策略
roles/
  xui_service/
    defaults/main.yml              服务名、操作和批量默认值
    vars/main.yml                  规范化单元名、查询命令和目标状态
    tasks/main.yml                 依次导入 validate、read、change、verify
  xui_config/
    defaults/main.yml              服务名和配置操作默认值
    vars/                          固定路径、SQLite 参数与 3.12.0 内置模板
    tasks/main.yml                 分派只读采样、预演、保存和变更
    tasks/panel.yml、core.yml       面板和实际 Xray 进程身份
    tasks/subscription.yml         独立订阅检测，复用 listeners.yml
    tasks/inspect.yml、snapshot.yml 模板、运行快照和脱敏摘要
    tasks/plan.yml、policy.yml      出口保护、候选生成和静态校验
    tasks/save.yml、apply.yml       私有文件、互斥、事务和条件恢复
    tasks/restart.yml、verify.yml   同步重启、连续两次复查
    templates/                     Jinja2 统计、出口策略和 SQLite 事务
```

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `xui_service` | `x-ui` | 两个角色共用的 systemd 服务名，可带 `.service` |
| `xui_action` | `status` | 服务角色支持 status、start、stop、restart |
| `xui_batch` | `1` | 服务批量，入口用它设置 play 的 `serial`，角色只校验数值 |
| `xui_operation` | `inspect` | 配置角色支持 inspect、subscription、export、ipv4 |

原入口在 play 中固定只读操作和默认批量，避免清单中的操作变量触发写入。用 `-e` 覆盖操作或批量。服务名仍可按组、主机或 `-e` 指定。单独调用角色时，清单变量可覆盖角色的 `defaults`，请核对清单和额外变量。

例如在仓库根目录自建剧本，查询服务状态并独立检测订阅。外部项目可复制所需的完整角色目录，或将本仓库的 `roles` 绝对路径加入 `ANSIBLE_ROLES_PATH`。两个角色仅使用 Ansible 内置模块和过滤器、YAML 与 Jinja2。没有自定义模块或插件，运行时不调用测试脚本。服务命令和配置重启均在当前批次同步完成。配置重启失败必须在同一 `block/rescue` 内处理，延迟到 play 末尾的 handler 无法保证这一点。

```yaml
---
- hosts: xui
  gather_facts: false
  strategy: linear
  vars:
    xui_action: status
    xui_operation: subscription
  roles:
    - xui_service
    - xui_config
```

角色只校验当前批次。自建剧本需在 play 层设置分批和失败策略。服务变更可照搬 `manage.yml` 的首个 play，通过 `import_role` 的 `tasks_from: validate` 在分批前检查全部选中节点。配置入口对 inspect 和 subscription 同批检查，个别失败不阻止其他节点报告。export 和 ipv4 每批一台，失败即停。需要完整策略时可直接用 `ansible.builtin.import_playbook` 引入对应入口。

## 查询与变更

以下命令会连接实际节点。先确认 `--list-hosts` 的目标，再查询和预演。省略 `--limit` 会选中整个 `xui` 组。

```sh
# 默认只读，或显式指定 -e xui_action=status
ansible-playbook -i inventory/local.yml manage.yml
ansible-playbook -i inventory/local.yml manage.yml --limit ui01
# 预演滚动重启，只查询当前状态并报告预计变更
ansible-playbook -i inventory/local.yml manage.yml --limit stable -b -K -e xui_action=restart -e xui_batch=1 --check
```

按需单独运行下面的变更命令。建议先在 canary 上验证业务可用性，再操作 stable。

```sh
# 启动
ansible-playbook -i inventory/local.yml manage.yml --limit canary -b -K -e xui_action=start
# 停止，会中断服务
ansible-playbook -i inventory/local.yml manage.yml --limit ui01 -b -K -e xui_action=stop
# 滚动重启，每批一台
ansible-playbook -i inventory/local.yml manage.yml --limit stable -b -K -e xui_action=restart -e xui_batch=1
```

## 服务管理结果与限制

- 用 `-e` 指定操作和批量。连接前先校验所有选中节点的参数。`xui_batch` 默认 1，接受 1 至 9 位正整数，无前导零。批量达到目标总数时会在同一批执行，请根据剩余容量设置。
- 每批先读取 LoadState、ActiveState 和 SubState。查询时 inactive 或 failed 会照实显示，查询成功仅代表读到了已加载单元的状态。服务缺失、未加载、主机不可达或命令失败会报错。
- start 已 active 或 stop 已 inactive 时跳过变更。restart 每次都执行，也会启动已停止的服务。`--check` 仍需连接和读取权限，只预测变更，无法验证实际变更权限或最终状态。
- 变更后重新读取状态，启动和重启要求 active，停止要求 inactive。首次检查未通过时每隔 2 秒重试，最多重试 5 次。等待 systemctl 命令本身的时间另计。任何节点失败即停止后续批次，同批其他节点可能已经变更，无自动回滚。修复后先查询，再用 `--limit` 选择需要重试的主机。
- 仅检查 systemd 即时状态，无法保证面板、代理链路或后续运行正常。没有摘流、持续探测或零中断保证。
- 本地测试用三个 local 别名和临时目录里的模拟 systemctl，覆盖单机筛选、默认只读、服务名、预演、启停幂等、分批重启、命令失败、状态不符、服务缺失和非法参数。真实 SSH、sudo、Linux systemd 和 3x-ui 尚未联调。

## 获取配置和检测订阅

以下命令使用同一个 `xui` 清单和 `xui_service` 变量。先用 `--list-hosts` 确认范围。建议用 root 或 `-b -K`，需能读取进程、SQLite 和配置文件。操作由 `-e xui_operation=...` 选择，与 `manage.yml` 的 `xui_action` 独立。

```sh
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --list-hosts
# inspect 是默认操作，按节点显示脱敏摘要
ansible-playbook -i inventory/local.yml config.yml --limit ui01 -b -K
# 独立只读检测，支持 --check，无需运行 Xray 或执行 ipv4
ansible-playbook -i inventory/local.yml config.yml --limit stable -b -K -e xui_operation=subscription
# 显式导出到目标节点，每次生成新文件。加 --check 只预测
ansible-playbook -i inventory/local.yml config.yml --limit ui01 -b -K -e xui_operation=export
```

**适用环境**为官方 3x-ui **v3.12.0** 的 Linux systemd 标准安装。要求服务 active，MainPID 对应 `/usr/local/x-ui/x-ui`，工作目录为 `/usr/local/x-ui`，面板持有 `/etc/x-ui/x-ui.db`，可读取 Linux `/proc` 下的进程、线程、文件描述符和网络表。未适配 PostgreSQL、容器、改路径、面板开发版或其他版本。只读操作也会核对面板版本。请只对可信安装和可信配置运行。

**配置角色新增的节点依赖**

- 在节点 PATH 中准备 `sqlite3` CLI。建议使用带 JSON 功能的 SQLite 3.38 或更高版本，本地验证版本为 3.43.2。需要 URI 文件名、`-readonly`、`-json`、`-bail`、`AS MATERIALIZED`、`json_tree` 和 `json_extract`。除订阅外还需 CLI 的 `readfile()`。仅有 Python sqlite3 库不够。角色先用 `mode=ro` 和 `-readonly` 检查能力与表访问，读取已提交的 WAL 数据，缺库不会新建。缺少功能或权限时失败，不尝试安装依赖。服务角色不需要 SQLite。
- 需要常规 Linux 工具 `find`、`readlink`（支持多个路径）、`cat`。实际保存或变更还用到 `id`、`mkdir`、`dd`（支持 `conv=fsync`）、`sync`（支持目录参数）及 `rmdir`，建议 GNU coreutils 和 findutils。首次使用可先在目标机运行 `sqlite3 -version`，再用默认只读剧本验证。预演无需私有目录，不能验证落盘和写库权限。
- **信任边界有变化**。Ansible 会通过连接读取配置、环境和进程证据，在控制端内存中解析和生成配置。只在可信控制端、受保护的 SSH 连接、可信清单和回调环境中运行。敏感任务使用 `no_log`、禁用 diff，不缓存为持久 facts，配置不会作为命令行参数。禁止开启 `ANSIBLE_DEBUG`、打印 hostvars、注册结果或使用会收集原始变量的插件。不要启用全局可读的 Ansible 临时文件。使用受保护的控制端与节点临时目录，优先提权至 root。常规输出只显示白名单摘要、阶段和文件位置。

- [面板设置](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/web/service/setting.go)从 SQLite 的 `settings` 表读取 `xrayTemplateConfig`。缺行时按该版本[内置模板](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/web/service/config.json)处理。面板[合并入站等设置](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/web/service/xray.go)后[写出并启动 Xray](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/xray/process.go)。读取配置要求找到唯一对应的 Xray 子进程，核对其工作目录和 `-c bin/config.json`。运行快照是该进程使用的磁盘文件，无法证明后续 API 热更新的全部内存状态。摘要分别统计入站、出口、直连及显式策略，标明出口是否一致。计数本身不能证明策略生效。
- 导出包含完整 Xray 模板 `template` 和运行配置 `runtime`，不导出面板账号表、整库或外部证书文件。明文文件可能包含密码、私钥、UUID 等，保存在节点 `/var/lib/xui-private/export-<随机值>.json`，目录 0700、文件 0600，拒绝不安全的目录。备份采用同一权限。不要打印、提交、粘贴到日志或复制到仓库。按需通过受控加密通道取回并及时清理，工具不会自动过期删除。

### 订阅三态

上游 [sub.Server.Start](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/sub/sub.go) 读取 `subEnable`，关闭时跳过订阅监听。内置默认开启，订阅端口默认 2096，Web 默认 2053，Web 可受 `XUI_PORT` 覆盖。检测不请求订阅 URL，不输出端口、链接或密钥，也不改库或重启。

| 结果 | 依据 |
| --- | --- |
| 已开启 | 显式开关为真，连续两次确认面板进程持有 Web 与订阅 TCP 监听，无订阅端口冲突 |
| 已关闭 | 显式开关为假，面板只监听 Web，所在网络命名空间的订阅端口无 TCP 监听 |
| 无法判断 | 缺少显式开关、非法值、重复行、同端口、额外监听、开关与运行证据冲突、进程变化、权限不足或不可达等，节点报错 |

检测通过 `/proc/<MainPID>/fd` 的 socket inode 和 tcp、tcp6 监听表交叉核对。结果是采样时的本机证据，无法确认公网可用性、反向代理或其他服务器的订阅服务。只读检查会继续报告其他可达节点。

## 强制所有 Xray 直连出口仅使用 IPv4

[3x-ui v3.12.0 发布流程](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/.github/workflows/release.yml)打包 Xray **26.11.9**。写入仅接受这组版本，未知版本即使能通过语法校验也可能忽略关键字段。先确认可以中断连接，避开面板编辑、升级、热更新及其他自动化，备妥独立维护入口和常规整库备份。

```sh
# 先预演，校验候选运行配置，不写库、不生成备份、不重启
ansible-playbook -i inventory/local.yml config.yml --limit ui01 -b -K -e xui_operation=ipv4 --check
# 单机应用，核查业务后再逐台推广
ansible-playbook -i inventory/local.yml config.yml --limit ui01 -b -K -e xui_operation=ipv4
ansible-playbook -i inventory/local.yml config.yml --limit ui01 -b -K
ansible-playbook -i inventory/local.yml config.yml --limit stable -b -K -e xui_operation=ipv4
```

1. 要求模板与运行快照的出口完全一致。按[配置解析优先级](https://github.com/XTLS/Xray-core/blob/v26.11.9/infra/conf/xray.go)，对所有显式 `freedom` 及别名 `direct` 移除会覆盖新值的旧策略字段，将 `streamSettings.sockopt.domainStrategy` 设为 `ForceIPv4`。[拨号器](https://github.com/XTLS/Xray-core/blob/v26.11.9/transport/internet/dialer.go)在没有可用 IPv4 时失败，不回落到 IPv6。DNS 查询本身仍可能涉及 AAAA 或 IPv6。
2. 域名策略不拦截 IPv6 字面量。在每个直连出口的 `settings.finalRules` 最前加入 `{"action":"block","ip":["::/0"]}`，利用 [Freedom 最终规则](https://github.com/XTLS/Xray-core/blob/v26.11.9/proxy/freedom/freedom.go)覆盖 TCP 和 UDP。保留原路由、默认出口顺序、其他过滤规则及无关配置。已有路由仍能选择非直连代理，代理服务器连接、远端出口、DNS 传输、面板和系统其他流量均不在保证范围内。工具不更改系统 IPv6、路由、防火墙或 sysctl。
3. 无直连出口、直连绑定 IPv6、代理链（如会使最终规则失效的 `dialerProxy`）、重定向、特殊传输、WireGuard 等不支持的场景会报错。校验要求 Xray 有 TCP 监听，使用节点实际二进制通过 stdin 执行 `run -test`，不回显原始诊断。预演也要具备读取及校验权限。无变更即跳过备份和重启。
4. 有差异时仅备份目标模板原值及拟写入值，落盘、同步并回读校验。使用 `mode=rw` 打开已有库，在 `BEGIN IMMEDIATE` 内按二进制核对旧值和行数，更新目标后再次检查再提交。SQL 通过 stdin 传入，值由 SQLite 从私有备份解析，内容不拼入 SQL。检查失败时 `-bail` 退出并撤销未提交事务。固定每次一台，重启整个面板服务，会断开连接。连续两次核对新 Xray 进程、TCP 监听、持久值和生成出口，再静态校验生成配置。该检查不能替代业务端到端验证。
5. 重启或复查失败时，若模板仍匹配此次写入，自动恢复原值或删除本次新增行，重新启动并复查。出现并发改写时拒绝覆盖，回滚未确认会明确报错。失败即停，已成功的其他节点保留变更。断电、进程被杀或连接异常可能中断恢复。
6. 从写入到复查和回滚，节点私有目录内以独占创建的 `apply.lock/` 互斥，结束后移除。若中断遗留锁，先确认没有仍在运行的变更、核对库和进程，再用 `rmdir /var/lib/xui-private/apply.lock` 移除空锁目录。外部面板编辑不受该锁约束，值比较也无法识别先改变再改回相同值的情况。

### 维护窗口人工恢复

当自动恢复未确认时，先检查服务和当前模板。节点上的 `/var/lib/xui-private/backup-<随机值>.json` 中 `original` 是原始模板字符串，`null` 表示原来使用内置默认，`applied` 是本次写入值。若已回到原值，无需再写库。确认节点及备份对应后，可在该节点以 root 执行下列恢复，替换实际服务名和备份路径。若值已变化则保持停机并人工核对，避免覆盖其他编辑。

```sh
systemctl stop x-ui.service &&
sqlite3 -batch -bail -init /dev/null 'file:/etc/x-ui/x-ui.db?mode=rw' <<'SQL' && systemctl start x-ui.service
PRAGMA temp_store=MEMORY;
BEGIN IMMEDIATE;
CREATE TEMP TABLE backup(doc TEXT NOT NULL CHECK(json_valid(doc)));
INSERT INTO backup VALUES(CAST(readfile('/var/lib/xui-private/backup-替换为实际编号.json') AS TEXT));
CREATE TEMP TABLE guard(ok INTEGER NOT NULL CHECK(ok=1));
INSERT INTO guard SELECT
  json_type(doc,'$.applied')='text' AND
  (json_type(doc,'$.original')='null' OR json_valid(json_extract(doc,'$.original'))) AND
  (SELECT count(*) FROM settings WHERE key='xrayTemplateConfig')=1 AND
  (SELECT value FROM settings WHERE key='xrayTemplateConfig') COLLATE BINARY = json_extract(doc,'$.applied')
FROM backup;
DELETE FROM settings WHERE key='xrayTemplateConfig'
  AND (SELECT json_type(doc,'$.original') FROM backup)='null';
UPDATE settings SET value=(SELECT json_extract(doc,'$.original') FROM backup)
  WHERE key='xrayTemplateConfig';
INSERT INTO guard SELECT CASE WHEN json_type(doc,'$.original')='null'
  THEN (SELECT count(*) FROM settings WHERE key='xrayTemplateConfig')=0
  ELSE (SELECT count(*) FROM settings WHERE key='xrayTemplateConfig')=1 AND
       (SELECT value FROM settings WHERE key='xrayTemplateConfig') COLLATE BINARY = json_extract(doc,'$.original')
END FROM backup;
COMMIT;
SQL
```

恢复后用 `manage.yml` 查询状态，执行 `config.yml` 核对配置，并单独验证业务。

## 本地验证

```sh
export PYENV_VERSION=ansible-virtual-env-3.11.11
ansible-playbook -i inventory/example.yml config.yml --syntax-check
python tests/smoke.py
python tests/policy.py
python tests/config_smoke.py
# 可选，传入本机可信的官方 Xray 26.11.9 可执行文件
python tests/xray_local.py /path/to/xray
```

离线测试会单独调用角色，核对变量覆盖、服务预检和拒绝策略。配置回归需要本机 sqlite3 CLI 和上述常规命令。测试使用真实临时 SQLite WAL 库、伪进程表和模拟 systemctl、Xray，检查脱敏、文件权限、预演、幂等、漂移、异常回滚、停批与订阅三态。可通过 `--suite config`、`--suite sqlite` 或 `--suite subscription` 单独运行。SQLite 测试覆盖重复字段、缺失库、前后并发写入、触发器破坏写后校验及缺行恢复。真实 Xray 测试只在本机回环地址运行，要求支持 IPv6 回环。测试用静态 DNS、已有路由和放行规则，对照变更前后的 TCP/UDP 目标收包结果。尚未对真实节点、Linux systemd、SSH、sudo、运行中的 3x-ui 或公网链路联调。
