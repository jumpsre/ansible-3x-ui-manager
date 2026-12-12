"""用临时主机密钥和标准输入输出上的 sshd 测试真实 OpenSSH；不监听网络端口。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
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
    env.update(ANSIBLE_CONFIG=str(project / "ansible.cfg"), ANSIBLE_VARS_ENABLED="")
    env.pop("XUI_VAULT_PASSWORD_FILE", None)

    def invoke(*args, ok=True, only=True, plain=False):
        tags = ["--tags", "ssh_host_key"] if only else []
        extra = [] if plain else ["-i", "import_ssh.yml"]
        result = subprocess.run(["ansible-playbook", "-vvv", *extra, "-i",
                                 "inventory/local.yml", "import.yml", "--limit", "selected", *tags, *args],
                                cwd=project, env=env, capture_output=True, text=True, timeout=45)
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
    assert "主机密钥冲突" in invoke("-e", "xui_import_host_key=" + rotate("replacement"), ok=False)
    assert known.read_bytes() == saved
    proxy.write_text("#!/bin/sh\nexit 1\n")
    assert "请检查网络、代理" in invoke(ok=False)
    config.write_text("Host node\n ProxyJump jump.invalid\nHost jump.invalid\n StrictHostKeyChecking ask\n")
    assert "跳板的 SSH Host 配置" in invoke(ok=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        test(Path(directory).resolve())
    print("离线 SSH 主机身份测试通过")
