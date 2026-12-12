# 用 Ansible 批量管理 3x-ui

适用于已经安装 3x-ui、由 systemd 管理服务的 Linux 节点。默认逐台读取状态。只有显式指定 `xui_action=start`、`stop` 或 `restart` 才会变更服务。工具不安装或升级软件，不修改开机启动项、面板配置或数据库。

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

## 结果与限制

- 用 `-e` 指定操作和批量。连接前先校验所有选中节点的参数。`xui_batch` 默认 1，接受 1 至 9 位正整数，无前导零。批量达到目标总数时会在同一批执行，请根据剩余容量设置。
- 每批先读取 LoadState、ActiveState 和 SubState。查询时 inactive 或 failed 会照实显示，查询成功仅代表读到了已加载单元的状态。服务缺失、未加载、主机不可达或命令失败会报错。
- start 已 active 或 stop 已 inactive 时跳过变更。restart 每次都执行，也会启动已停止的服务。`--check` 仍需连接和读取权限，只预测变更，无法验证实际变更权限或最终状态。
- 变更后重新读取状态，启动和重启要求 active，停止要求 inactive。首次检查未通过时每隔 2 秒重试，最多重试 5 次。等待 systemctl 命令本身的时间另计。任何节点失败即停止后续批次，同批其他节点可能已经变更，无自动回滚。修复后先查询，再用 `--limit` 选择需要重试的主机。
- 仅检查 systemd 即时状态，无法保证面板、代理链路或后续运行正常。没有摘流、持续探测或零中断保证。
- 本地测试用三个 local 别名和临时目录里的模拟 systemctl，覆盖单机筛选、默认只读、服务名、预演、启停幂等、分批重启、命令失败、状态不符、服务缺失和非法参数。真实 SSH、sudo、Linux systemd 和 3x-ui 尚未联调。
