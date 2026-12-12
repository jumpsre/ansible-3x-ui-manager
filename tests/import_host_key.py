"""用临时主机密钥和标准输入输出上的 sshd 测试真实 OpenSSH；不监听网络端口。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test(tmp):
    project = tmp / "project"
    group = project / "inventory/group_vars/all"
    group.mkdir(parents=True)
    shutil.copytree(ROOT / "roles/xui_import", project / "roles/xui_import")
    for file in ["import.yml", "import_ssh.yml"]:
        shutil.copy(ROOT / file, project)
    (project / "ansible.cfg").write_text("[ssh_connection]\nssh_args=-o StrictHostKeyChecking=no\n")
    (group / "vault.yml").write_text("THIS_VAULT_MUST_NEVER_BE_READ")
    (group / "main.yml").write_text("ansible_port: 12345\nansible_ssh_common_args: '-o ProxyCommand=false'\n")
    sshd = shutil.which("sshd") or "/usr/sbin/sshd"
    known = tmp / "known_hosts"
    known.write_text("# preserved\n")
    known.chmod(0o600)
    config = tmp / "ssh_config"
    proxy = tmp / "private-proxy-marker"
    server = tmp / "sshd_config"
    proxy.write_text(f'#!/bin/sh\n[ "$1" = target.invalid ] && [ "$2" = 32023 ] || exit 1\nexec "{sshd}" -i -f "{server}"\n')
    proxy.chmod(0o700)
    config.write_text(f"""Host node
 HostName target.invalid
 HostKeyAlias test-alias
 UserKnownHostsFile {known}
 GlobalKnownHostsFile /dev/null
 ProxyCommand {proxy} %h %p
""")
    inventory = {"xui": {"hosts": {"selected": dict(ansible_host="node", ansible_port=32023,
                 ansible_ssh_common_args=f"-F {config}")}}}
    (project / "inventory/local.yml").write_text(yaml.safe_dump(inventory))
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
    home = tmp / "home"
    home.mkdir()
    env.update(HOME=str(home), PATH=str(Path(sys.executable).parent) + os.pathsep + env["PATH"],
               ANSIBLE_CONFIG=str(project / "ansible.cfg"), ANSIBLE_VARS_ENABLED="")
    env.pop("XUI_VAULT_PASSWORD_FILE", None)

    def invoke(*args, ok=True, only=True, plain=False, ask=False, host="selected"):
        tags = ["--tags", "ssh_host_key"] if only else []
        extra = [] if plain else ["-i", "import_ssh.yml"]
        result = subprocess.run(["ansible-playbook", "-vvv", *extra, "-i",
                                 "inventory/local.yml", "import.yml", "--limit", host, *tags, *args,
                                 *(["--ask-vault-pass"] if ask else [])],
                                cwd=project, env=env, input="synthetic-key\n" if ask else None,
                                capture_output=True, text=True, timeout=45)
        output = result.stdout + result.stderr
        assert "private-proxy-marker" not in output and "THIS_VAULT_MUST_NEVER_BE_READ" not in output
        assert (result.returncode == 0) == ok, output[-2000:]
        return output

    def rotate(name):
        key = tmp / name
        subprocess.run(["ssh-keygen", "-q", "-N", "", "-t", "ed25519", "-f", key], check=True)
        server.write_text(f"HostKey {key}\nPasswordAuthentication no\nPubkeyAuthentication no\n")
        return subprocess.check_output(["ssh-keygen", "-lf", str(key) + ".pub"], text=True).split()[1]

    pin = rotate("first")
    assert "缺少目标的可信主机密钥" in invoke(ok=False, only=False)
    assert "与独立指纹不符" in invoke("-e", "xui_import_host_key=SHA256:" + "X" * 43, ok=False)
    fp = ["-e", "xui_import_host_key=" + pin]
    assert "预计登记" in invoke("--check", *fp)
    assert known.read_text() == "# preserved\n"
    pub = (tmp / "first.pub").read_text().strip()
    assert "已登记主机密钥" in invoke("-e", json.dumps({"xui_import_host_key": pub}))
    saved = known.read_bytes()
    assert saved.startswith(b"# preserved\n|1|")
    subprocess.run(["ssh-keygen", "-F", "test-alias", "-f", known], check=True, stdout=subprocess.DEVNULL)
    assert "changed=0" in invoke(*fp)
    assert "changed=0" in invoke(plain=True)
    assert "XUI_VAULT_PASSWORD_FILE" in invoke(ok=False, only=False)
    # 验证同一 SSH 清单的登录阶段。握手仍走管道内 sshd，登录替身绝不访问网络。
    key = home / ".config/ansible/vault_pass"
    key.parent.mkdir(parents=True)
    key.write_text("synthetic-key")
    key.chmod(0o600)
    vault = group / "vault.yml"
    vault.write_text("vault_ssh_password: THIS_VAULT_MUST_NEVER_BE_READ\n")
    subprocess.run(["ansible-vault", "encrypt", "--vault-password-file", key, vault],
                   cwd=project, env=env, check=True)
    client = tmp / "test-ssh"
    client.write_text(f"""#!{sys.executable}
import os, sys
from pathlib import Path
args = sys.argv[1:]
with Path({str(tmp / "ssh-calls")!r}).open("a") as calls:
    calls.write("1")
assert {str(config)!r} in args
if "-G" in args or "-NT" in args:
    if args[-1] == "node":
        assert "User=fixture" in args and "Port=32023" in args
    os.execvp("ssh", ["ssh", *args])
command = args[-1].strip()
assert 'User="fixture"' in args and "Port=32023" in args
assert "ControlPath=none" in args and "StrictHostKeyChecking=yes" in args
assert "PasswordAuthentication=no" not in args and "BatchMode=yes" not in args
assert os.environ.get("SSH_ASKPASS_REQUIRE") == "force"
if command != "true":
    # 仅在临时家目录中执行 Ansible 的本机模块或只读诊断。
    assert os.environ.get("FIXTURE_MODULES") == "1"
    os.execl("/bin/sh", "sh", "-c", command)
with Path({str(tmp / "attempts")!r}).open("a") as f:
    f.write("1")
error = Path({str(tmp / "error")!r}).read_text()
if error:
    print("private-proxy-marker " + error, file=sys.stderr)
    sys.exit(255)
""")
    client.chmod(0o700)
    inventory["xui"]["vars"] = {"ansible_user": "group_default"}
    with (group / "main.yml").open("a") as settings:
        settings.write("ansible_user: fixture\n")
    inventory["xui"]["hosts"]["selected"].update(ansible_become=True,
                                                  ansible_ssh_executable=str(client))
    (project / "inventory/local.yml").write_text(yaml.safe_dump(inventory))
    for n, (error, message) in enumerate([
        ("Permission denied (publickey,password)", "SSH 身份认证失败"),
        ("Host key verification failed", "SSH 主机密钥校验失败"),
        ("Connection timed out", "SSH 连接中断"),
        ("", "SSH 无提权登录成功"),
    ], 1):
        (tmp / "error").write_text(error)
        assert message in invoke("--check", "-b", "--tags", "ssh_login", "--vault-password-file",
                                 str(key), ok=not error, only=False)
        assert (tmp / "attempts").read_text() == "1" * n
    # 仅父清单提供连接表达式。通过交互式 Vault 参数走完整 SSH 插件链。
    host = inventory["xui"]["hosts"].pop("selected")
    del host["ansible_port"], host["ansible_ssh_common_args"]
    source = tmp / "install-result.env"
    source.write_text("XUI_ACCESS_URL=https://ui.example:2053/fixture/\nXUI_PANEL_PORT=2053\n"
                      "XUI_WEB_BASE_PATH=fixture/\nXUI_API_TOKEN=FakeImportToken\n")
    host.update(ansible_become=False, ansible_python_interpreter=sys.executable,
                xui_install_result=str(source))
    inventory["xui"]["hosts"]["hk02"] = host
    (project / "inventory/local.yml").write_text(yaml.safe_dump(inventory))
    route_file = group / "main.yml"
    route = dict(ansible_port=32023, ansible_ssh_common_args=f"-F {config}", ansible_user="fixture")
    route_file.write_text(yaml.safe_dump(route))
    env.update(ANSIBLE_PIPELINING="true", FIXTURE_MODULES="1")
    dest = project / "inventory/host_vars/hk02.yml"

    def run_hk02(*args, ok=True):
        output = invoke(*args, host="hk02", only=False, ask=True, ok=ok)
        assert "FakeImportToken" not in output
        return output

    # 无标签正式命令首先生成密文，再逐字比对已有密文。
    run_hk02()
    saved_target = dest.read_bytes()
    assert saved_target.startswith(b"$ANSIBLE_VAULT;")
    assert "changed=0" in run_hk02()
    assert "changed=0" in run_hk02("--check")
    assert "changed=0" in run_hk02("--tags", "import_format", "--check")
    assert "SSH 无提权登录成功" in run_hk02("--tags", "ssh_login")
    assert "changed=0" in run_hk02("--tags", "ssh_host_key")
    source.write_text(source.read_text().replace("FakeImportToken", "FakeImportTokenChanged"))
    assert "文件冲突" in run_hk02(ok=False)
    assert "文件冲突" in run_hk02("--check", ok=False)
    assert dest.read_bytes() == saved_target
    dest.unlink()
    calls = (tmp / "ssh-calls").read_bytes()
    assert "--tags import_format --check" in run_hk02("--tags", "import_format", ok=False)
    assert (tmp / "ssh-calls").read_bytes() == calls and known.read_bytes() == saved
    assert not dest.exists()
    assert "changed=1" in run_hk02("--check")
    assert not dest.exists()
    calls = (tmp / "ssh-calls").read_bytes()
    # 跳过路由初始化也必须安全失败，不能尝试默认端口。
    assert "_import_route" in run_hk02("--start-at-task", "xui_import : 用实际 SSH 登录执行一次无提权的 true", ok=False)
    assert (tmp / "ssh-calls").read_bytes() == calls
    del route["ansible_port"]
    route_file.write_text(yaml.safe_dump(route))
    assert "请核对 inventory/group_vars/all/main.yml" in run_hk02(ok=False)
    assert (tmp / "ssh-calls").read_bytes() == calls
    assert not dest.exists()

    route["ansible_port"] = 32023
    route_file.write_text(yaml.safe_dump(route))
    assert "主机密钥冲突" in invoke("-e", "xui_import_host_key=" + rotate("replacement"), ok=False, host="hk02")
    assert known.read_bytes() == saved
    proxy.write_text("#!/bin/sh\nexit 1\n")
    assert "请检查网络、代理" in invoke(ok=False, host="hk02")
    config.write_text("Host node\n ProxyJump jump.invalid\nHost jump.invalid\n StrictHostKeyChecking ask\n")
    assert "跳板的 SSH Host 配置" in invoke(ok=False, host="hk02")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        test(Path(directory).resolve())
    print("离线 SSH 主机身份测试通过")
