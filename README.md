# 用 Ansible 批量管理 3x-ui

适用于已经安装 3x-ui、由 systemd 管理服务的 Linux 节点。`manage.yml` 默认逐台读取服务状态，只有显式指定 `xui_action=start`、`stop` 或 `restart` 才会变更服务，不修改开机启动项、面板配置或数据库。`config.yml` 默认只读检查运行配置，可显式查询状态、检查订阅、导出运行配置或强制直连 IPv4。可选的 `import.yml` 从节点安装结果只读采集并在控制端生成加密的 `inventory/host_vars/<主机>.yml`。三个剧本都不安装或升级软件。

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
- 优先用 ssh-agent，或加 `--private-key ~/.ssh/id_ed25519`。默认不提权。变更示例使用 `-b -K` 通过 sudo 提权并交互输入密码，免密 sudo 删去 `-K`，已有足够权限可去掉两项。需要 SSH 密码时使用 `-k`。若各机密码不同，可用 Ansible Vault 加密对应变量并加 `--ask-vault-pass`（详见下文“为个别节点单独设置 SSH（含 root）密码”）。
- 仅使用可信的清单和额外变量。不要把密码、私钥、Vault 密码或面板令牌写入命令行、仓库或日志。本地清单默认被 Git 忽略，提交前仍需核对文件。manage.yml 无需面板登录凭据。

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

## 从节点安装结果生成加密变量（可选）

单独运行 `import.yml` 才会调用 `xui_import`。它通过已有 SSH 连接只读采集每台选中节点的 `/etc/x-ui/install-result.env`（可通过 `xui_install_result` 覆盖路径），在控制端生成 `inventory/host_vars/<inventory_hostname>.yml`。它不写节点、不访问面板 API、不验证令牌是否有效。`manage.yml` 与 `config.yml` 不会自动导入。也可跳过导入，按下一节手工维护 Vault。

仅当控制端未设置 `XUI_VAULT_PASSWORD_FILE` 时，导入使用当前用户的 `~/.config/ansible/vault_pass`。已有该文件即可继续。使用其它密码文件时，显式指定其规范绝对路径，例如保留旧约定的 `export XUI_VAULT_PASSWORD_FILE="$HOME/.config/xui-manager/vault-pass"`。显式空值、相对路径、缺失或不安全的文件都会停止导入。要恢复默认选择可执行 `unset XUI_VAULT_PASSWORD_FILE`。

两种路径均须位于可信控制端的仓库外，路径各级不含符号链接。文件须由当前用户持有、权限 0400 或 0600、没有其它硬链接、大小 1 至 4096 字节，内容为单行无空格可打印 ASCII 密码。请使用与已有密文匹配的密码。仅首次建立全新 Vault 时，在私有目录中创建并备份密码：

```sh
umask 077
mkdir -p "$HOME/.config/ansible"
(set -C && openssl rand -hex 32 > "$HOME/.config/ansible/vault_pass")
```

### 入口与常用参数选择

- **仅导入时设置 `ANSIBLE_VARS_ENABLED=''`**：防止 Ansible 在角色预检前自动加载已有 `host_vars`、`group_vars` 或跟随其中的符号链接。导入完成后的离线核对以及 `manage.yml`、`config.yml` **不要**设置该变量。
- **单清单入口（不带 `-i import_ssh.yml`）**：适用于所有 SSH 参数（地址、端口、用户、代理、私钥等）直接写在 `inventory/local.yml` 或本地 OpenSSH 配置中、且不依赖 `inventory/group_vars/all/` 的场景（例如仅用密钥认证）。此时无需传 `--vault-password-file` 或 `--ask-vault-pass`。对 SSH 密码与全局 `vault_ssh_password` 不同的个别节点，导入时同样应不带 `-i import_ssh.yml`，改用单清单并配合 `-u <用户名> -k` 或 SSH 密钥认证（详见下文“为个别节点单独设置 SSH（含 root）密码”）。
- **复用全局 SSH 连接设置（带 `-i import_ssh.yml`）**：如果端口、代理、可选全局用户名或 SSH 登录密码由 `inventory/group_vars/all/main.yml` 和整文件加密的 `inventory/group_vars/all/vault.yml` 提供，禁用变量插件后单独使用 `inventory/local.yml` 会丢失这些设置，追加 `-i import_ssh.yml` 可在预检通过后按白名单安全提取。
- **`--vault-password-file` 与 `--ask-vault-pass` 的区别（仅配合 `-i import_ssh.yml` 使用）**：
  - 这两个命令行参数在 `import.yml` 中**仅用于解密 `inventory/group_vars/all/vault.yml`（SSH 组变量 Vault）**，不会用于加密新生成的 `host_vars` 或解密已有 `host_vars`（后者始终使用上文的控制端密码文件 `XUI_VAULT_PASSWORD_FILE` 或默认 `~/.config/ansible/vault_pass`）。
  - SSH 组变量 Vault 与控制端输出共用同一密码文件时，可传 `--vault-password-file "${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}"` 免交互批量运行；Ansible 会在角色预检前读取该文件，请先确认所指文件可信且满足上文的路径和权限要求。
  - 若 SSH 组变量 Vault 使用独立密码或希望交互输入，将 `--vault-password-file ...` 换为 `--ask-vault-pass`，按提示提供 **SSH 组变量 Vault** 的密码；输出文件与已有密文核对仍使用控制端密码文件。
- **`-b` / `-b -K` 提权参数的按需使用**：仅控制远端读取 `/etc/x-ui/install-result.env` 的权限。登录用户可直接读取（如 `root`）时不加 `-b` 和 `-K`；需要免密 `sudo` 时加 `-b`；`sudo` 需要密码时加 `-b -K`。控制端预检与写入始终不提权，`--tags ssh_host_key` 和 `--tags ssh_login` 也不提权。

### 批量导入所有节点或按组导入

以下以复用全局 SSH 连接设置（`-i import_ssh.yml -i inventory/local.yml`）为例说明整批导入或按组导入步骤；若使用单清单入口，去掉每条命令中的 `-i import_ssh.yml` 和 `--vault-password-file` / `--ask-vault-pass` 即可。

1. **确认目标主机**（离线查看，不连接节点，也无需 Vault 密码）：

```sh
# 省略 --limit 默认选中整个 xui 组；也可使用 --limit <组名>（例如 --limit canary）分批导入
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml --list-hosts
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml --limit canary --list-hosts
```

2. **全量（或按组）只读预演**：追加 `--check` 先整批预演一次，集中发现缺少 `known_hosts` 主机密钥、SSH 认证或提权失败、安装结果缺失或格式问题，以及已有 `host_vars` 空占位/冲突文件（不创建或修改任何本地文件）：

```sh
vault_file="${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}"
# SSH 组变量 Vault 使用独立密码时，将 --vault-password-file "$vault_file" 换为 --ask-vault-pass
# 需要提权读取节点文件时按需追加 -b 或 -b -K；按组执行时追加 --limit <组名>
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml \
  --check --vault-password-file "$vault_file"
```

3. **正式全量（或按组）导入**：预演全部通过（或已处理异常节点）后去掉 `--check` 执行：

```sh
vault_file="${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}"
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml \
  --vault-password-file "$vault_file"
```

- 内容一致的已导入节点保持 `changed=0`，不修改原文件。
- 个别节点失败不影响其它节点成功写入，也不会回滚已成功的节点；控制端本地写入串行执行（`throttle: 1`），避免并发冲突。
- 修复异常节点后，可用 `--limit <主机>` 单独重跑，或直接全量重跑（已一致节点自动跳过变更）。

4. **导入后离线核对**：去掉 `ANSIBLE_VARS_ENABLED=''`，恢复正常变量插件，离线核对清单分组与主机拓扑，并验证全部加密的 `group_vars` 与 `host_vars` 均可正常解密和解析（`--graph` 仅核对拓扑，在 ansible-core 2.19 中不会强制解密 `host_vars`；追加 `--list >/dev/null` 返回退出码 `0` 即可确认全部密文可解且不向终端输出明文，切勿添加 `--vars`）：

```sh
ansible-inventory -i inventory/local.yml \
  --vault-password-file "${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}" --graph
ansible-inventory -i inventory/local.yml \
  --vault-password-file "${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}" --list >/dev/null
```

（若 `group_vars` 与 `host_vars` 使用不同密码，可使用多个 `--vault-id` 核对，或先用 `ansible-vault rekey` 统一密码。）

**单清单入口简例**（省略 `--limit` 同样选中整个 `xui` 组，单机可加 `--limit ui01`，提权参数按需增减）：

```sh
ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/local.yml import.yml --list-hosts
ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/local.yml import.yml --check -b -K
ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/local.yml import.yml -b -K
```

### 复用全局 SSH 设置（`import_ssh.yml`）的约束

- 仅在信任以下两个普通文件及其所在目录时使用 `import_ssh.yml`，且路径不得含符号链接。从 `inventory/group_vars/all/main.yml` 读取 `ansible_port`（有效整数）、`ansible_ssh_common_args`（静态字符串，可为空）及可选的 `ansible_user`（静态非空用户名）。SSH 密码取自整文件加密的 `inventory/group_vars/all/vault.yml` 中的 `vault_ssh_password`（非空字符串）。代理命令在控制端执行，勿在参数中放密码。清单启用严格主机密钥检查、禁用自动更新主机密钥、禁用连接复用且禁止重试，请勿覆盖这些保护。
- `import_ssh.yml` 仅供 `import.yml` 使用。用户名按以下顺序选择：显式 `-e ansible_user=<账号>`、清单中该主机直接指定的 `ansible_user`、上述 `main.yml` 的用户名、清单组默认值。若 `main.yml` 省略用户名，则沿用原清单和 SSH 配置。端口、代理和登录密码仍可由清单组或主机覆盖。不要用 `-e @文件` 整体加载组变量，这会覆盖主机设置和提权选项。
- 仍须在启动前设置 `ANSIBLE_VARS_ENABLED=''`，角色内检查无法阻止启动时的自动加载。已有加密的 `inventory/host_vars/<主机>.yml` 可能为普通命令覆盖用户名、密码或私钥；导入跳过该文件及其它组变量中的连接设置，并在发布时核对已有目标密文、保留冲突文件。路径以剧本目录为准。

### 单机排障：SSH 主机密钥、登录与安装结果格式

整批预演若在个别节点报出主机信任、登录或安装结果问题，可用 `--limit <主机>`（以下用示例主机 `ui01`）配合对应标签单独定位。使用单清单入口时去掉命令中的 `-i import_ssh.yml` 和 Vault 参数。

1. **首次登记或排查 SSH 主机密钥（`--tags ssh_host_key`）**：以下命令只检查所选节点，无需 SSH 或 Vault 密码，不验证登录或 sudo。使用与导入相同的清单、端口、代理和 OpenSSH 配置，支持 `HostKeyAlias` 以及加哈希的 `known_hosts`。正常导入已自动执行该检查。

```sh
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml --limit ui01 --tags ssh_host_key
```

- **缺少可信记录**：登录服务商网页控制台或物理控制台，执行 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256`。如果 sshd 配置了其它主机密钥，可用 `sshd -T | awk '$1=="hostkey"{print $2}'` 查找路径，对与协商算法一致的 **.pub** 文件执行上述命令；也可以请可信运维人员通过独立渠道提供该公钥。将下面占位值换成控制台给出的完整指纹或公钥逐台登记；追加 `--check` 可先预演（若仅在完整导入预演中传 `xui_import_host_key`，角色会提示先去掉 `--check` 配合 `--tags ssh_host_key` 完成登记）。

```sh
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml \
  --limit ui01 --tags ssh_host_key -e 'xui_import_host_key=SHA256:替换为独立核验的指纹'
```

  也可将额外变量写成 `-e '{"xui_import_host_key":"ssh-ed25519 AAAA…"}'`，填入完整公钥。登记会经过代理获取协商公钥、核对指纹、严格握手验证，再向 OpenSSH 第一份用户 `known_hosts` 追加一条哈希记录并复核。登记需要支持 `KnownHostsCommand` 且未由外部 `KnownHostsCommand` 接管信任的 OpenSSH 环境；外部管理环境请通过其管理入口登记。重复执行已匹配时显示 `changed=0`。
- **密钥冲突或已撤销**：在控制台核对目标地址、端口和换钥记录，由管理员处理原有信任。角色保留已有条目。
- **网络或代理错误**：核对代理监听端口、跳板及其已有信任。OpenSSH 的 `ProxyJump` 跳板有独立的 Host 配置，须设置 `BatchMode yes`、`StrictHostKeyChecking yes`、`UpdateHostKeys no`、`ControlPath none`，且不得禁用本地主机校验（保持 `NoHostAuthenticationForLocalhost no`）。自定义 `ProxyCommand` 须来自可信配置，可非交互执行；如它调用 SSH，同样要为该跳板启用这些设置。
- **旧备份**：可在控制端用 `ssh-keygen -F '[实际地址]:端口' -lf ~/.ssh/known_hosts.old` 查询已知可信备份，也支持哈希记录。使用 `HostKeyAlias` 时按 OpenSSH 实际查询名称检索。确认备份来源、目标和密钥仍可信后可使用该指纹；不必恢复整个文件。

2. **单独核对 SSH 无提权登录（`--tags ssh_login`）**：先核对主机密钥，再通过 Ansible 的 SSH 认证执行一次无提权的 `true`，无需远端 Python 或 sudo，也不读取安装结果；`--check` 同样执行探测。正常导入已包含该检查，排障时才需单独执行：

```sh
vault_file="${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}"
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml \
  --limit ui01 --tags ssh_login --check --vault-password-file "$vault_file"
```

登录失败后停止该主机的导入，按输出提示优先处理主机信任、认证、控制端依赖或网络类别错误。若登录成功而后续采集失败，再检查远端 Python、文件路径及提权参数（`-b` / `-b -K`）。

3. **只读核对安装结果格式（`--tags import_format --check`）**：已确认 SSH 登录成功时，可单独运行字段诊断。它沿用严格主机密钥检查和 SSH Vault 认证，在节点内通过 Python 3 读取安装结果并只返回固定字段的布尔判定，跳过登录探测、面板请求、加密和发布。必须同时附带 `--check`（单独保留 `--tags import_format` 会在 SSH 握手前提示补上 `--check` 并停止）。需要 sudo 时加 `-b`，需要交互式 sudo 密码时再加 `-K`：

```sh
vault_file="${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}"
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml \
  --limit ui01 --tags import_format --check --vault-password-file "$vault_file"
```

如果 SSH Vault 使用独立密码，将 `--vault-password-file "$vault_file"` 替换为 `--ask-vault-pass`。收到字段错误时按中文提示核对相应配置；收到读取失败时，先核对节点上的文件权限和提权方式。格式通过后，沿用成功诊断时的清单、Vault 认证和提权参数，去掉 `--tags import_format` 先 `--check` 预演完整导入（含已有 `inventory/host_vars/<主机>.yml` 语义核对），确认无误后再去掉 `--check` 正式导入：

```sh
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/local.yml import.yml \
  --limit ui01 --ask-vault-pass
```

### 导入校验与输出

- 预演仍需连接节点读取安装结果、验证控制端密码格式并核对已有变量文件，不创建或修改输出目录与文件。安装结果文件上限 64 KiB。仅按行读取数据，支持 `KEY=value`、可选 `export`、成对单引号或双引号及令牌尾部的 `=`。不执行命令、不展开变量、不支持转义、多行值和行尾注释。四项必须各出现一次且非空。忽略其它键，包括 `XUI_USERNAME`、`XUI_PASSWORD`，不会用它们登录 SSH 或面板。
- `XUI_ACCESS_URL` 必须明确使用 HTTPS 或仅限 127.0.0.1 的 HTTP。接受 ASCII 主机名或 IPv4，拒绝用户信息、查询和片段。用 `XUI_PANEL_PORT`（1 至 65535）补齐或核对端口，去掉路径后生成 `xui_api_origin`。URL 只有根路径或没有路径时使用 `XUI_WEB_BASE_PATH`，其它路径须与规范化后的基础路径一致（忽略末尾斜杠）。对于缺少开头斜杠的非空路径，导入会补一个 `/` 后再校验并写入 `xui_api_base_path`；已有开头斜杠的路径保持原样。每段仅含字母、数字、下划线、连字符或波浪号，不含 `panel/api`。`XUI_API_TOKEN` 原样映射为 `xui_api_token`，只允许字母、数字、`._~+/-` 和末尾的 `=` 填充。首次使用 `config.yml` 前务必独立核对地址归属。
- 主机别名须以字母、数字或下划线开头，可再含点和连字符，最多 250 字符，避免连续点、尾点、变量文件扩展名和仅大小写不同的别名。控制端 `inventory` 目录须归当前用户所有且组和其他人不可写，`host_vars` 目录权限 0700，已有 `.yml` 文件权限 0600，使用支持硬链接的本地文件系统。受信任的工作目录和密码路径在运行期间不得被其它程序替换。
- 新文件通过控制端 `throttle: 1` 串行写入：先在同一目录创建 0600 密文临时文件，再用硬链接原子创建目标文件，写入后会解密复核。同名目录、无扩展名文件、`.yaml`、`.json` 或链接均报错并保留。单个节点失败不会影响或回滚其它节点。
- **已有变量文件（严禁自动覆盖）**：发布阶段限制读取不超过 1 MiB 的普通文件，始终使用控制端密码文件（`XUI_VAULT_PASSWORD_FILE` 或默认 `~/.config/ansible/vault_pass`；`--ask-vault-pass` 仅用于解密 SSH 组变量 Vault，不会用于 `host_vars`）解密并按语义核对 `xui_api_origin`、`xui_api_base_path` 和 `xui_api_token`，绝不自动修改或覆盖已有文件。
  - 三项取值均与安装结果一致（忽略排版、注释、键顺序、换行符及已有文件中的其它变量，例如按主机单独设置的 `ansible_password`、`ansible_user`、`xui_api_ca_path`、`xui_api_timeout` 等）：不修改原文件，显示 `changed=0`（存在其它变量时在提示中说明保留）。
  - 其余情况一律报错并保留原文件，按脱敏类别说明具体原因（不显示任何敏感值）：非 Vault 密文、控制端密码文件无法解密、解密后不是有效 YAML 或非变量映射、不含变量的空占位 Vault 文件、API 变量使用内联密文、缺少导入所需变量（仅列缺失键名）、或取值与安装结果存在差异（仅列差异键名）。
  - 处理方式：密码不一致时可执行 `ansible-vault rekey --new-vault-password-file <控制端密码文件> <文件>` 改用同一密码；内容需调整时使用 `ansible-vault edit <文件>` 维护；确认旧文件（如空占位文件）无需保留时，先将其安全移出 `inventory/host_vars` 目录再重新导入。
- 后续加载该清单的剧本（包括 `manage.yml` 与 `config.yml`）需要加 `--vault-password-file "${XUI_VAULT_PASSWORD_FILE-$HOME/.config/ansible/vault_pass}"` 或交互提供相同密码。勿输出清单变量或开启调试及持久化日志。
- 离线验证说明见文末“离线回归”中的 `tests/import_smoke.py` 与 `tests/import_host_key.py`（均使用隔离环境、临时清单与合成凭据，不连接真实节点）。

## 面板 API 与 Vault

`manage.yml` 的 `xui_service` 仅通过 SSH 查询指定的 systemd 字段，使用 `ansible.builtin.systemd_service` 同步变更。即使面板停止或没有令牌也可管理。`manage.yml` 与 `config.yml` 都在 play 中设置默认只读操作，使用 `-e` 显式指定变更。自行复用角色时要自行配置分批和停批。

`config.yml` 中的 `xui_api` 在**目标节点**执行 `ansible.builtin.uri`。仅使用已获授权的 Bearer 令牌，不登录、不创建令牌。请核对地址确实指向该节点自己的面板，避免把令牌发给其他机器。每台主机使用独立的加密变量文件。若希望管理服务时完全不加载 Vault，可将文件放在清单外，仅对 config.yml 使用加密变量文件，或另备服务清单。

```sh
umask 077
mkdir -p inventory/host_vars
ansible-vault create inventory/host_vars/ui01.yml
```

在 Vault 编辑器中填写下列变量，已有文件使用 `ansible-vault edit`。示例只展示格式。

```yaml
xui_api_origin: https://panel.example.org:2053
xui_api_base_path: /example/
xui_api_token: "替换为已有令牌本身"
# xui_api_ca_path: /etc/ssl/certs/panel-ca.pem
# xui_api_timeout: 15
```

- origin 不含路径或尾斜杠。HTTPS 使用节点信任链和主机名校验，可指定节点上的 CA 文件。仅允许 127.0.0.1 使用明文 HTTP。基础路径默认 `/`，可带多级路径，不包含 `panel/api`。令牌不带 Bearer 前缀。超时单位为秒（1 至 120 的整数，默认 15）。
- `xui_api` 始终开启 TLS 证书与主机名/IP 校验（`validate_certs: true`），不支持全局跳过；校验失败时按脱敏类别提示具体原因与处理方向：
  - **证书已过期**：公信 CA 证书（如 Let's Encrypt 短期 IP 证书或域名证书）过期时，需在对应节点续期面板 TLS 证书并重载面板服务，同时检查自动续期任务（如 `acme.sh`）与证书有效期，确认未被其它脚本覆盖。
  - **证书尚未生效**：核对节点系统时钟与证书有效期。
  - **主机名或 IP 不匹配**：核对证书 SAN 与 `xui_api_origin`。
  - **自签证书或私有 CA 未信任**：替换为受信任 CA 签发的证书、将私有 CA 加入节点系统信任库，或在对应主机的 `inventory/host_vars/<主机>.yml` 中配置 `xui_api_ca_path` 指向节点上的 PEM 证书路径。
  - **签发链不完整**：核对面板完整证书链、节点系统 `ca-certificates` 或按主机配置 `xui_api_ca_path`。
  - **`xui_api_ca_path` 不可读或 PEM 无效**：核对节点上该路径为非空绝对路径、文件存在、当前执行用户可读且内容为有效 PEM 证书。
- 禁止代理、重定向和 netrc。HTTP 200 且 JSON 中 `success` 为布尔真才继续。敏感任务使用 `no_log` 并禁用 diff。不要开启调试器、持久化变量、打印 hostvars、记录 HTTP 头和正文或提交任何真实连接信息。检查面板和反向代理的访问日志策略。Vault 只保护静态文件，控制端和目标机均须可信。
- 已核对 [v3.4.2 认证](https://github.com/MHSanaei/3x-ui/blob/v3.4.2/internal/web/controller/api.go) 和 [v3.12.0 权限](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/web/controller/api.go)。前者使用启用的 API 令牌，后者 status 可用 monitor，setting 和 xray 接口需 admin。不要把 node-admin 当作 admin。地址或权限错误时可能返回 401、403、404 或登录页面。未适配其它版本、开发版和二次打包版本。
- 标准安装目录为 `/usr/local/x-ui`，除 status 与 subscription 外要求 active 面板、可读 Linux /proc、systemctl、find、readlink、cat 等常用命令。status 与 subscription 仅调用面板 API，无需提权（不加 -b/-K）且不访问 /proc。运行文件相关操作要求唯一的标准 Xray 子进程和 `-c bin/config.json`。导出和备份需要 dd 支持 conv=fsync、sync 和私有目录写权限。剧本不直接访问数据库。

### 为个别节点单独设置 SSH（含 root）密码

- **日常剧本（`manage.yml`、`config.yml`）**：
  - **主机级密文覆盖**：在 `inventory/host_vars/<节点名>.yml` 中使用 `ansible-vault edit`（尚未创建文件时用 `ansible-vault create`）单独设置 `ansible_password`，可按需一并显式设置 `ansible_user`（如 `root`）与 `ansible_port`。`host_vars` 优先级高于 `inventory/group_vars/all/`，会覆盖全局连接凭据（以 `root` 登录时无需再传 `-b -K`）：
    ```yaml
    # 在 ansible-vault edit inventory/host_vars/ui01.yml 中按需追加（保留原有 API 变量）：
    ansible_user: root
    ansible_port: 2222
    ansible_password: "替换为该节点独立的 SSH 密码"
    ```
  - **复用集中 Vault 备用键**：也可在整文件加密的 `inventory/group_vars/all/vault.yml` 中增加备用密码键（如 `vault_ssh_password_alt`），并在对应 `inventory/host_vars/<节点名>.yml` 中引用 `ansible_password: "{{ vault_ssh_password_alt }}"`（`import.yml` 读取 `vault.yml` 时仅提取 `vault_ssh_password`，忽略新增键）。
  - **操作顺序提醒**：未通过 `import.yml` 导入过的新节点，建议先完成 `import.yml` 生成含三项 API 变量的加密文件，再用 `ansible-vault edit` 追加 `ansible_password` 等连接变量。若提前新建了缺少三项 API 变量的 `host_vars` 文件，后续运行 `import.yml` 会按“严禁自动覆盖”原则报错并保留原文件；已含三项 API 变量及额外连接变量的文件，重跑 `import.yml` 且 API 值不变时会保持 `changed=0` 并保留额外变量。
- **导入剧本（`import.yml`）**：
  - 由于 `import.yml` 启用 `ANSIBLE_VARS_ENABLED=''`（不读取 `host_vars` 与 `group_vars`），且 `-i import_ssh.yml` 会绑定全局 `vault_ssh_password`（清单组变量优先级高于 `-k`），对 SSH 密码与全局不同的个别节点，导入（含 `--tags ssh_login` / `--tags import_format --check`）时应**不带 `-i import_ssh.yml`**，改用单清单并传 `-u <用户名> -k`（交互输入该节点 SSH 密码）或改用 SSH 密钥（`ssh-agent` / `--private-key`）。
  - **使用单清单入口的注意点**：
    1. 去掉 `-i import_ssh.yml` 后不会读取 `inventory/group_vars/all/main.yml`，须提前在 `inventory/local.yml` 该主机下或本机 `~/.ssh/config` 中配好非默认端口与代理（切勿写入明文密码）。
    2. 若 `inventory/local.yml` 在组或主机层显式设置了 `ansible_user`（例如示例中的 `ansible_user: deploy`），清单变量优先级高于 `-u`，此时请在 `inventory/local.yml` 该主机下设置 `ansible_user`，或改用 `-e ansible_user=<用户名>` 配合 `-k`；以 `root` 登录可直接读取安装结果时无需 `-b -K`。
  - **单机预演与导入示例**（无需 `--vault-password-file` / `--ask-vault-pass`，输出密文仍使用控制端密码文件 `XUI_VAULT_PASSWORD_FILE` 或 `~/.config/ansible/vault_pass`，且依然强制严格 SSH 主机密钥校验）：
    ```sh
    # 缺少主机密钥时，先不带 -i import_ssh.yml 和 -k 登记指纹：
    # ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/local.yml import.yml --limit ui01 --tags ssh_host_key -e 'xui_import_host_key=SHA256:替换为独立核验的指纹'
    # 若 local.yml 未在组/主机层固定 ansible_user，可直接用 -u root -k；
    # 若 local.yml 已定义 ansible_user，请改用 -e ansible_user=root -k 或在 local.yml 该主机下覆盖 ansible_user
    ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/local.yml import.yml \
      --limit ui01 -u root -k --check
    ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/local.yml import.yml \
      --limit ui01 -u root -k
    ```

## 配置与订阅

```sh
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -e xui_operation=status
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -b -K
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -b -K -e xui_operation=ipv4_check
ansible-playbook -i inventory/local.yml config.yml --ask-vault-pass -b -K -e xui_operation=ipv4_check
# 检查并仅修改未开启 ForceIPv4 的节点（先 --check 预演，确认后去掉 --check 正式执行；需要 sudo 密码时保留 -b -K）
ansible-playbook -i inventory/local.yml config.yml --ask-vault-pass -b -K -e xui_operation=ipv4_check -e xui_ipv4_fix=true --check
ansible-playbook -i inventory/local.yml config.yml --ask-vault-pass -b -K -e xui_operation=ipv4_check -e xui_ipv4_fix=true
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -e xui_operation=subscription
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -b -K -e xui_operation=export
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -b -K -e xui_operation=ipv4 --check
# 明确允许面板自愈、保存及自动热更新或重启后再执行
ansible-playbook -i inventory/local.yml config.yml --limit ui01 --ask-vault-pass -b -K -e xui_operation=ipv4
```

| xui_operation | 数据来源与限制 |
| --- | --- |
| status | GET server/status，只显示已校验的面板版本及核心状态。上游返回缓存状态 |
| inspect（默认） | xui_config 结合状态与 SSH 读取的 bin/config.json，显示入站、出口、直连和策略计数 |
| subscription | 独立的 xui_subscription 通过 API 校验连接后读取 POST setting/all 的 subEnable 开关（关闭输出绿色 ok，开启输出红色 FAILED! 告警），无需提权、不访问 /proc，也不要求运行中的核心 |
| export | 仅在节点生成包含 runtime 的 export-*.json，--check 只预测 |
| ipv4_check | 默认（`xui_ipv4_fix=false`）仅基于运行文件 bin/config.json 只读核对所有 `freedom`/`direct` 直连出站策略是否为 `ForceIPv4`（全部为 `ForceIPv4` 输出绿色 ok，缺失或非 `ForceIPv4`/被覆盖输出红色 FAILED!）；传 `-e xui_ipv4_fix=true` 时改为逐台（`serial: 1`）执行，已合规节点直接跳过修改且不写备份/不调 `xray/`，仅对未开启节点复用安全修改链路（`--check` 仅预演不写入） |
| ipv4 | --check 仅根据运行文件预估，实际应用还需读取、复核并更新持久模板 |

状态、检查、订阅和默认只读的 IPv4 核查（`xui_ipv4_fix=false`）同批执行（`serial: '100%'`），个别失败或未达标不影响其他节点报告。导出、IPv4 变更以及 `ipv4_check` 开启 `xui_ipv4_fix=true` 时每批一台，失败停止后续批次。

**严格只读边界**。两个版本的 [POST xray/](https://github.com/MHSanaei/3x-ui/blob/v3.4.2/internal/web/controller/xray_setting.go) 都可能拆开嵌套模板并写回。[GET server/getConfigJson](https://github.com/MHSanaei/3x-ui/blob/v3.4.2/internal/web/service/server.go) 会[生成配置](https://github.com/MHSanaei/3x-ui/blob/v3.4.2/internal/web/service/xray.go)，调用 [AddTraffic](https://github.com/MHSanaei/3x-ui/blob/v3.4.2/internal/web/service/inbound_traffic.go)，可能续费、禁用用户或联动其他节点。因此上述只读操作、导出和全部预演均避开两条路径，无法导出持久模板。运行文件可能落后于热更新，不能用于还原模板或证明内存状态。v3.4.2 尤其需要注意这一点。

**如何看输出**。剧本和任务名称、操作预演、校验提示和检测结果使用中文。服务状态在中文说明后保留 systemd 原始字段，例如 `x-ui.service 未激活 （LoadState=loaded ActiveState=inactive SubState=dead）`。面板返回的核心状态 `running`、`stop`、`error` 分别显示为“运行中”“已停止”“异常”。Ansible 原生的 `PLAY`、`TASK`、`ok`、`changed`、`skipping`、`PLAY RECAP`、模块报错和敏感信息隐藏提示等仍可能显示英文。角色名、命令和传参不变。

**订阅开关检测**。经 `xui_api` 只读校验 `GET server/status` 后，仅依据面板 `POST setting/all` 返回的布尔字段 `subEnable`（对应面板“订阅设置 → 常规 → 启用订阅服务”）判断，无需 `-b -K` 提权、不读取 `/proc`，也不要求运行中的 Xray 核心；`--check` 与正式执行行为一致：
- `subEnable` 为假时：以正常绿色 `ok:` 输出“订阅服务已关闭”；同批节点全部关闭时剧本返回退出码 `0`。
- `subEnable` 为真时：以 Ansible 原生红色 `FAILED!` 告警输出“订阅服务已开启”，并使剧本返回非 0 退出码；由于 `config.yml` 设置 `any_errors_fatal: false`，不会阻断同批其它节点的检测与输出。
- 若返回了 1 至 65535 的非布尔整数 `subPort`，仅在“订阅服务已开启”或“订阅服务已关闭”后附带显示端口数字（例如`（订阅端口：2096）`），不以端口配置或进程监听作为判断条件，不访问订阅链接，也不验证订阅端口监听、反代或公网可达性。
- 明确区分异常兜底：已确认开启（`subEnable: true`）会直接输出“订阅服务已开启”并触发原生 `FAILED!`，不会落入异常兜底；仅当 `obj` 非对象、`subEnable` 缺失或非布尔值，或发生连接、认证、HTTP 状态、TLS 证书分类校验、面板版本、模板或误加提权等异常时，才进入异常兜底，输出“无法判断订阅状态（<阶段>）：<脱敏中文诊断>”（不含 URL、令牌、密码和正文）并标记该节点失败，同样不阻断同批其它节点。

**IPv4 只读核查（`ipv4_check`）**。基于 `xui_api`、`panel`、`/proc` 核心进程与 `bin/config.json` 做全批只读核对（非 `root` 用户通常需要 `-b` 或 `-b -K` 提权），聚焦检查运行配置中是否存在显式 `freedom`/`direct` 直连出站，以及所有直连出站策略是否已设置为 `ForceIPv4`（兼容 `streamSettings.sockopt.domainStrategy`、`settings.domainStrategy`、`settings.targetStrategy` 与出站顶层 `targetStrategy`，且不被同对象上非 `ForceIPv4` 字段覆盖；不以 `::/0` 拦截规则或核心版本配对作为失败条件，仅在摘要中附带提示是否含首条 `::/0` 拦截）。绝不调用 `POST xray/` 或 `GET server/getConfigJson`，也不写备份或修改任何配置；加或不加 `--check` 行为一致：
- **已设置 ForceIPv4（绿色）**：以正常绿色 `ok:` 输出“出站规则已设置 ForceIPv4”及脱敏摘要（直连出站数量、命中策略字段、是否含首条 `::/0` 拦截）；同批全部达标时剧本返回退出码 `0`。
- **未设置 ForceIPv4（红色）**：缺少显式 `freedom`/`direct` 出站，或任一直连出站未设置 `ForceIPv4`、策略为其它值（如 `AsIs`/`UseIPv4`）或存在非 `ForceIPv4` 冲突字段时，以 Ansible 原生红色 `FAILED!` 输出“出站规则未设置 ForceIPv4：<脱敏中文原因>”，不落入异常兜底，也不阻断同批其它节点输出。
- **检测过程异常**：API 不可达、权限不足读取 `/proc` 或 `bin/config.json`、核心未运行或 `xui_api` 面板版本校验未通过等情况，走 `block/rescue` 输出“读取、校验或备份失败（<阶段>）：<脱敏诊断>”，明确区分检测异常与策略未达标。
- **可选自动修复未开启节点（`xui_ipv4_fix=true`）**：`xui_ipv4_fix` 默认为 `false`（严格校验为布尔值 `true`/`false` 或不含首尾空格的字符串 `'true'`/`'false'`，且仅允许在 `xui_operation=ipv4_check` 下设为 `true`，其它操作下传 `true` 会直接拦截报错）。开启后需要读取 `/proc`、写节点 `/var/lib/xui-private/backup-*.json` 与调用面板接口，非 `root` 用户请按需保留 `-b` 或 `-b -K` 提权，剧本以 `serial: 1` 逐台执行：
  - **已开启 `ForceIPv4` 的节点**：直接跳过修改，不调用 `POST xray/`、不生成节点备份，输出绿色 `ok:`（`changed=false`，提示无需修改）。
  - **未开启 `ForceIPv4` 的节点（`--check` 预演）**：复用 `plan.yml` 校验官方版本配对（`3.4.2`/`26.6.27` 或 `3.12.0`/`26.11.9`）、策略安全性与核心 `run -test` 并预测变更，输出 `changed:` 计划结果，不写备份、不调用写接口。
  - **未开启 `ForceIPv4` 的节点（正式执行）**：完整复用安全修改链路（版本配对校验 -> `policy.yml` -> `plan.yml` -> `/var/lib/xui-private/backup-*.json` 备份 -> `apply.yml` 更新 `xraySetting` 并回读复核，失败时走条件恢复并停止后续批次）；成功后以黄色 `changed:` 输出“已将未开启 ForceIPv4 的节点修改为强制 IPv4 并通过复核”及节点备份路径（不输出配置正文、URL 或令牌）。
- **与 `ipv4`（含 `--check`）的区分**：`ipv4_check`（默认 `xui_ipv4_fix=false`）仅只读核对直连出站 `ForceIPv4` 策略并输出绿/红结果；`ipv4_check -e xui_ipv4_fix=true` 仅对尚未开启 `ForceIPv4` 的节点按安全链路补齐（已通过 `settings.domainStrategy=ForceIPv4` 等方式合规的节点直接跳过，不做备份或写入）；而 `ipv4`（含 `--check`）则是全量严格直连 IPv4 改造方案（对所有选中节点统一写入 `sockopt.domainStrategy`、26.6.27 `targetStrategy`、清理冲突旧字段、首条 `::/0` 拦截，并执行 `run -test` 与持久模板校验/应用）。`ipv4_check` 默认不执行核心 `run -test` 也不查询持久模板（`v3.4.2` 热更新后运行文件可能滞后于内存状态，如需全量统一规范仍以 `ipv4` 为准）。

## 严格直连 IPv4

仅支持官方 [3.4.2 配 26.6.27](https://github.com/MHSanaei/3x-ui/blob/v3.4.2/.github/workflows/release.yml) 和 [3.12.0 配 26.11.9](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/.github/workflows/release.yml)。先准备独立备份和维护入口，暂停其他编辑、升级及自动化。确认模板为有效 JSON 且无重复键，JSON 解码无法保留重复键、原始格式和注释。

1. 对全部显式 freedom/direct 设置 sockopt.domainStrategy=ForceIPv4，移除覆盖策略的旧字段，26.6.27 另外设置 [freedom 的 targetStrategy](https://github.com/XTLS/Xray-core/blob/v26.6.27/infra/conf/freedom.go)。首条 finalRules 拦截 ::/0，防止 IPv6 字面量绕过域名策略。保留其余规则、路由和出口顺序。拒绝无直连、IPv6 绑定、代理链、重定向、特殊传输和 WireGuard 等不支持的配置。策略范围不含非直连代理、DNS 传输、面板、操作系统或其他流量。
2. 预演和应用都通过节点已有核心执行 version 与 stdin 的 run -test，检查候选运行文件。实际应用才调用 xray/，即使无需变更也可能触发上游自愈。拒绝动态订阅出口或出口漂移。旧版热更新后若仅磁盘策略滞后且规范化后完全一致，可判为模板无需变更。此时不备份、不调用 update。
3. 变更前将 original、applied 和 outboundTestUrl 写入节点 /var/lib/xui-private/backup-*.json。目录 0700，文件 0600，校验属主和 SHA-256。导出文件同样保护。文件含秘密，应按需加密归档并及时清理。备份记录的是 API 返回的有效值，无法恢复自愈前的嵌套内容或区分缺省值与显式值。
4. 写前复核进程、运行文件和 API 快照。按 [update 实现](https://github.com/MHSanaei/3x-ui/blob/v3.12.0/internal/web/controller/xray_setting.go) 提交表单 xraySetting 和原 outboundTestUrl。面板可能分步保存并自行热更新或重启。剧本不追加重启，不盲重试写入。回读完整模板、测试 URL、进程及监听。3.12.0 或核心进程变化时额外核对运行文件出口。API 没有原子比较写入，检查和提交之间仍有竞态。
5. 请求或校验失败时先回读。仍为原值时不重写，精确匹配候选且面板身份一致时才尝试恢复原模板并复核。出现第三方修改、上游额外规范化、连接中断或无法确认时需人工处理。回滚成功也停批。若核心已停止，面板保存不一定会启动它。人工恢复时先隔离并发写入，在可信节点比对备份与当前状态，经面板恢复 original 和测试 URL，再检查核心、监听及实际业务。不要把备份、运行文件或令牌贴到终端日志。

## 离线回归

```sh
export PYENV_VERSION=ansible-virtual-env-3.11.11
ansible-playbook -i inventory/example.yml manage.yml --syntax-check
ansible-playbook -i inventory/example.yml config.yml --syntax-check
ANSIBLE_VARS_ENABLED='' ansible-playbook -i inventory/example.yml import.yml --syntax-check
ANSIBLE_VARS_ENABLED='' ansible-playbook -i import_ssh.yml -i inventory/example.yml import.yml --syntax-check
python tests/smoke.py
python tests/policy.py
python tests/config_smoke.py
python tests/subscription_smoke.py
python tests/import_smoke.py
python tests/import_host_key.py
```

`manage.yml` 与 `config.yml` 运行路径仅使用 Ansible 内置模块、YAML 与 Jinja；`import.yml` 额外在控制端使用本地 action plugin（`xui_import_group_user`、`xui_import_publish`）及 OpenSSH/登录诊断辅助脚本（`host_key.py`、`login_ssh.py`），并在 `--tags import_format --check` 时通过标准输入在目标节点运行只读 Python 3 校验。全部 6 套 Python 测试均在隔离临时目录中执行，不需要真实节点、真实令牌或公网连接：

- `tests/smoke.py`：使用本地连接与模拟 `systemctl`，验证 `manage.yml` 的参数预检、只读状态查询、启停预演与幂等、分批滚动重启、故障或超时停批及角色独立复用。
- `tests/policy.py`：使用合成配置，验证 `xui_config` 出口策略转换、`ForceIPv4` / `targetStrategy` / `::/0` 拦截以及对不支持协议与字段的拒绝。
- `tests/config_smoke.py`：使用本地 HTTP 模拟面板、伪 `/proc` 进程证据、模拟 `systemctl` 与核心替身，验证 `config.yml` 的参数校验（含 `xui_ipv4_fix` 布尔与操作范围校验）、防注入与脱敏、拒绝重定向、订阅开关检测、IPv4 只读核查（双版本合规绿灯、各类不合规红灯、同批隔离与异常兜底）、`ipv4_check` 开启 `xui_ipv4_fix=true` 的 `--check` 预演、混合批量跳过合规节点并仅备份/修复未开启节点（覆盖 3.4.2 与 3.12.0）、不支持版本与写失败条件恢复停批、双版本（3.4.2 与 3.12.0）IPv4 幂等、并发漂移、部分保存、条件恢复及停批。
- `tests/subscription_smoke.py`：使用本地 HTTP 与自签/私有 CA HTTPS 模拟面板（不依赖 `/proc` 或 `systemctl`，并设置访问陷阱断言不会调用），验证 `xui_subscription` / `xui_api` 对订阅开启原生红色 `FAILED!` 告警（不落入异常兜底）、关闭绿色 `ok:` 及纯关闭批量返回 0、混合开启/关闭/异常同批互不阻断（含可选 `subPort` 展示与忽略异常/缺失端口字段）、`subEnable` 缺失或非布尔报错、缺失或未解密变量、细化 TLS 证书校验失败分类（自签、私有 CA 链未信任、签发链不完整、IP/主机名不匹配、已过期、未生效、`xui_api_ca_path` 信任/缺失/无效 PEM）与脱敏、HTTP 401/403/404/302/HTML、版本校验、多节点失败/不可达隔离、模板与提权失败及分阶段脱敏中文诊断。
- `tests/import_smoke.py`：使用隔离 `HOME`、临时清单与合成数据，验证 `import.yml` 的控制端密码文件校验、字段语法与路径规范化、原子创建、已有 `host_vars` 语义比对与严禁自动覆盖、脱敏报错分类以及 `import_ssh.yml` 连接参数隔离。
- `tests/import_host_key.py`：使用临时主机密钥、通过标准输入输出通信的 `sshd`（不监听网络端口）与登录替身，验证真实 OpenSSH 握手与指纹登记、`ProxyJump` 跳板严格配置检查、SSH 登录分类诊断及已有空占位文件的保护。

模拟结果不能证明真实 TLS 部署、面板写入、公网 SSH 路由或 TCP/UDP 出口行为。
