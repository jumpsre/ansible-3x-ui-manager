"""仅在临时仓库和本地连接上测试安装结果导入。"""
import base64
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

import yaml


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "fakeVaultMarker2026"
TOKEN = "FakeTokenMarker+/=="
PATH = "/PrivatePathMarker/"
SOURCE = f"""# 本地样例
XUI_ACCESS_URL='https://ui.example:2053{PATH}'
XUI_WEB_BASE_PATH = "{PATH}"
export XUI_PANEL_PORT=2053
XUI_API_TOKEN="{TOKEN}"
XUI_USERNAME=FakeUserMarker
XUI_PASSWORD='FakePassMarker $(touch executed)'
"""


def test(tmp):
    project = tmp / "project"
    inventory = project / "inventory"
    inventory.mkdir(parents=True)
    dest = inventory / "host_vars"
    shutil.copy(ROOT / "import.yml", project)
    shutil.copy(ROOT / "import_ssh.yml", project)
    shutil.copytree(ROOT / "roles/xui_import", project / "roles/xui_import")
    cfg = project / "ansible.cfg"
    cfg.write_text("[defaults]\nretry_files_enabled=False\n")
    key = tmp / "key"
    key.write_text(PASSWORD + "\n")
    key.chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
    home = tmp / "home"
    default_key = home / ".config/ansible/vault_pass"
    default_key.parent.mkdir(parents=True)
    env.update(ANSIBLE_CONFIG=str(cfg), HOME=str(home),
               PATH=str(Path(sys.executable).parent) + os.pathsep + env["PATH"],
               XUI_VAULT_PASSWORD_FILE=str(key))
    hosts = {}

    def add(name, data):
        src = tmp / f"source{len(hosts)}"
        src.write_bytes(data.replace("\n", "\r\n").encode())
        hosts[name] = dict(ansible_connection="local", ansible_python_interpreter=sys.executable,
                           xui_install_result=str(src))
        return src

    def write_inventory():
        data = {"xui": {"vars": {"ansible_user": "group_login"}, "hosts": hosts},
                "ungrouped": {"hosts": {"localhost": {"ansible_user": "controller_login",
                                                       "ansible_connection": "local",
                                                       "ansible_python_interpreter": sys.executable}}}}
        (inventory / "test.yml").write_text(yaml.safe_dump(data))

    def run(*args, fail=False, ssh=False, play="import.yml"):
        write_inventory()
        extra = ["-i", "import_ssh.yml"] if ssh else []
        proc = subprocess.run(["ansible-playbook", *extra, "-i", "inventory/test.yml", play,
                               "--diff", "-vvv", *args], cwd=project, capture_output=True,
                              env=dict(env, ANSIBLE_VARS_ENABLED=""), text=True, timeout=120)
        output = proc.stdout + proc.stderr
        for secret in (PASSWORD, PATH, TOKEN, "FakeSSHMarker", "FakeUserMarker", "FakePassMarker", "ui.example"):
            assert secret not in output and base64.b64encode(secret.encode()).decode() not in output
        assert not (project / "executed").exists()
        assert (proc.returncode != 0) == fail, output[-1800:]
        return output

    # 可选父组只读取两个受信任文件。损坏的其它变量不得自动加载。
    group = inventory / "group_vars/all"
    group.mkdir(parents=True)
    (group / "main.yml").write_text(yaml.safe_dump(dict(
        ansible_port=2345, ansible_ssh_common_args="-o ServerAliveInterval=17",
        ansible_user="global_login", ansible_python_interpreter="/unusable",
        ansible_become=True, ansible_connection="unusable", unrelated="ignored")))
    vault = group / "vault.yml"
    vault.write_text("vault_ssh_password: FakeSSHMarker\nunrelated: ignored\n")
    subprocess.run(["ansible-vault", "encrypt", "--vault-password-file", key, vault],
                   cwd=project, env=env, check=True)
    add("primary", SOURCE)
    add("custom", SOURCE)
    hosts["custom"].update(ansible_port=3456, ansible_password="custom", ansible_user="host_login",
                           ansible_ssh_common_args="custom")
    write_inventory()
    # 普通变量插件的实际合并结果用作基准；此时只有临时清单和合成 Vault。
    def normal_user(name):
        data = subprocess.check_output(["ansible", "-i", "inventory/test.yml", name,
                                        "-m", "debug", "-a", "var=ansible_user",
                                        "--vault-password-file", key], cwd=project, env=env, text=True)
        return json.loads(data[data.index("{"):])["ansible_user"]

    expected_users = {name: normal_user(name) for name in hosts}
    assert expected_users == {"primary": "global_login", "custom": "host_login"}
    dest.mkdir(mode=0o700)
    existing_login = dest / "primary.yml"
    existing_login.write_text("ansible_user: encrypted_host_login\n")
    existing_login.chmod(0o600)
    subprocess.run(["ansible-vault", "encrypt", "--vault-password-file", key, existing_login],
                   cwd=project, env=env, check=True)
    assert normal_user("primary") == "encrypted_host_login"
    (group.parent / "xui.yml").write_text("invalid: [")
    (project / "host_vars").mkdir()
    (project / "host_vars/primary.yml").write_text("invalid: [")
    (project / "verify.yml").write_text("""---
- hosts: xui
  gather_facts: false
  roles: [xui_import]
  tasks:
    - ansible.builtin.assert:
        that:
          - unrelated is undefined
          - ansible_user == expected_users[inventory_hostname]
          - hostvars['localhost'].ansible_user == (expected_controller | default('controller_login'))
          - ansible_port == (2345 if inventory_hostname == 'primary' else 3456)
          - ansible_password == ('FakeSSHMarker' if inventory_hostname == 'primary' else 'custom')
          - ansible_ssh_common_args == ('-o ServerAliveInterval=17' if inventory_hostname == 'primary' else 'custom')
          - "'StrictHostKeyChecking=yes' in ansible_ssh_args"
          - ansible_ssh_host_key_checking
      no_log: true
      tags: [always]
""")
    del env["XUI_VAULT_PASSWORD_FILE"]
    assert "未设置 XUI_VAULT_PASSWORD_FILE" in run("--check", ssh=True, fail=True)
    default_key.write_text("distinctSyntheticDefaultPassword")
    default_key.chmod(0o400)
    for value, message in [("", "已设置为空"), ("relative", "控制端绝对路径"),
                           (str(tmp / "missing"), "指定的文件不存在"),
                           (str(project / "bad"), "必须位于仓库外")]:
        env["XUI_VAULT_PASSWORD_FILE"] = value
        assert message in run("--check", "--limit", "primary", ssh=True, fail=True)
    linked = tmp / "key-symlink"
    linked.symlink_to(key)
    env["XUI_VAULT_PASSWORD_FILE"] = str(linked)
    assert "密码路径含符号链接" in run("--check", "--limit", "primary", ssh=True, fail=True)
    del env["XUI_VAULT_PASSWORD_FILE"]
    default_key.chmod(0o644)
    assert "0400 或 0600 普通文件" in run("--check", "--limit", "primary", ssh=True, fail=True)
    default_key.chmod(0o400)
    assert "--ask-vault-pass" in run("--check", ssh=True, fail=True)
    vault_args = ["--vault-password-file", str(key)]
    vault.rename(tmp / "linked")
    vault.symlink_to(tmp / "linked")
    assert "路径不得含符号链接" in run("--check", *vault_args, ssh=True, fail=True)
    vault.unlink()
    (tmp / "linked").rename(vault)
    run("--check", "--tags", "ssh_login", *vault_args, "-e", json.dumps({"expected_users": expected_users}),
        ssh=True, play="verify.yml")
    existing_login.unlink()
    dest.rmdir()
    assert "changed=1" in run("--check", *vault_args, ssh=True)
    assert not dest.exists()
    run(*vault_args, "-e", json.dumps({"expected_users": expected_users}), ssh=True, play="verify.yml")
    run("--check", *vault_args, "-e", json.dumps({
        "ansible_user": "explicit_login", "expected_controller": "explicit_login",
        "expected_users": dict.fromkeys(hosts, "explicit_login"),
    }), ssh=True, play="verify.yml")
    route = yaml.safe_load((group / "main.yml").read_text())
    del route["ansible_user"]
    (group / "main.yml").write_text(yaml.safe_dump(route))
    run("--check", *vault_args, "-e", json.dumps({
        "expected_users": {"primary": "group_login", "custom": "host_login"},
    }), ssh=True, play="verify.yml")
    assert sorted(p.name for p in dest.iterdir()) == ["custom.yml", "primary.yml"]
    assert list((project / "host_vars").iterdir()) == [project / "host_vars/primary.yml"]
    assert (project / "host_vars/primary.yml").read_text() == "invalid: ["
    subprocess.run(["ansible-vault", "view", "--vault-password-file", default_key, dest / "primary.yml"],
                   cwd=project, env=env, stdout=subprocess.DEVNULL, check=True)
    env["XUI_VAULT_PASSWORD_FILE"] = str(key)
    shutil.rmtree(dest)
    shutil.rmtree(group.parent)
    shutil.rmtree(project / "host_vars")
    hosts.clear()

    first = add("ui1", SOURCE.replace(f'WEB_BASE_PATH = "{PATH}"', f'WEB_BASE_PATH = "{PATH[1:]}"'))
    add("ui2", SOURCE.replace("https://ui.example:2053", "http://127.0.0.1")
        .replace(PATH, "/").replace(TOKEN, "true"))
    add("excluded", SOURCE)
    selected = ["--limit", "ui1,ui2"]
    run("--syntax-check")
    format_args = ("--tags", "import_format", "--check")
    assert "changed=0" in run(*format_args, *selected)
    assert not dest.exists()
    assert "请使用 --tags import_format --check" in run("--tags", "import_format", *selected, fail=True)
    assert "安装结果须是" in run("--limit", "ui1", "-e", "xui_install_result=/missing-synthetic-result",
                                  "--check", fail=True)
    assert "changed=1" in run("--check", *selected)
    assert not dest.exists()
    run(*selected)
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    assert sorted(p.name for p in dest.iterdir()) == ["ui1.yml", "ui2.yml"]
    for name, origin, path, token in [("ui1", "https://ui.example:2053", PATH, TOKEN),
                                      ("ui2", "http://127.0.0.1:2053", "/", "true")]:
        file = dest / (name + ".yml")
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert file.read_bytes().startswith(b"$ANSIBLE_VAULT;")
        expected = dict(xui_api_origin=origin, xui_api_base_path=path, xui_api_token=token)
        decrypted = subprocess.check_output(["ansible-vault", "view", "--vault-password-file",
                                             key, file], cwd=project, env=env)
        assert yaml.safe_load(decrypted) == expected
        loaded = json.loads(subprocess.check_output(["ansible-inventory", "-i", "inventory/test.yml",
                                                     "--host", name, "--vault-password-file", key],
                                                    cwd=project, env=env))
        assert {k: loaded[k] for k in expected} == expected

    target = dest / "ui1.yml"
    original = target.read_bytes()
    assert run(*selected).count("changed=0") == 2
    first.write_text(SOURCE.replace(TOKEN, "changed"))
    assert "文件冲突" in run("--limit", "ui1", fail=True)
    assert target.read_bytes() == original

    hosts.clear()
    for i, data in enumerate([
        SOURCE.replace("XUI_API_TOKEN", "OTHER"), SOURCE.replace(TOKEN, ""),
        SOURCE + "XUI_PANEL_PORT=2053\n", SOURCE.replace("2053", "65536"),
        SOURCE.replace(":2053", ":2054"), SOURCE.replace("https://", ""),
        SOURCE.replace("https:", "http:"), SOURCE.replace(PATH, "/wrong/", 1),
        SOURCE.replace(PATH, "/../"), SOURCE.replace(TOKEN, "{{lookup('pipe','touch executed')}}"),
        SOURCE.replace(TOKEN, "$(touch executed)"), SOURCE.replace(TOKEN + '"', TOKEN),
        SOURCE.replace("ui.example", "user@ui.example"), SOURCE.replace(PATH, "/?q=1"),
    ]):
        add(f"bad{i}", data)
    add("reserved", SOURCE.replace(f'WEB_BASE_PATH = "{PATH}"', 'WEB_BASE_PATH = "panel/api/"'))
    add("blankpath", SOURCE.replace(f'WEB_BASE_PATH = "{PATH}"', 'WEB_BASE_PATH = ""'))
    add("host", SOURCE.replace("ui.example", "256.0.0.1"))
    add("scheme", SOURCE.replace("https:", "http:"))
    add("token", SOURCE.replace(TOKEN, "SyntheticInvalidToken=" + "middle"))
    add("../escape", SOURCE)
    add("good", SOURCE)
    before = {f.name: f.read_bytes() for f in dest.iterdir()}
    diagnostics = run(*format_args, "--limit", "!../escape", fail=True)
    assert {f.name: f.read_bytes() for f in dest.iterdir()} == before
    formal = run(fail=True)
    for output in (diagnostics, formal):
        for message in ("XUI_PANEL_PORT 端口无效", "XUI_ACCESS_URL 端口与", "XUI_ACCESS_URL 格式无效",
                        "XUI_ACCESS_URL 的 HTTP", "XUI_ACCESS_URL 主机名", "XUI_WEB_BASE_PATH 路径无效",
                        "XUI_ACCESS_URL 路径与", "XUI_API_TOKEN 格式无效", "XUI_API_TOKEN 必须恰有一个",
                        "XUI_PANEL_PORT 必须恰有一个"):
            assert message in output, message
        assert "SyntheticInvalidToken" not in output
    assert (dest / "good.yml").is_file()
    assert not (inventory / "escape.yml").exists()
    assert sorted(p.name for p in dest.iterdir()) == ["good.yml", "ui1.yml", "ui2.yml"]

    hosts.clear()
    add("existing", SOURCE)
    existing = dest / "existing.yml"
    existing.write_text("manual: true\n")
    existing.chmod(0o600)
    run(fail=True)
    assert existing.read_text() == "manual: true\n"
    existing.unlink()
    existing.symlink_to(tmp / "missing")
    run(fail=True)
    assert existing.is_symlink() and not existing.exists()
    dest.rename(tmp / "saved")
    existing = tmp / "saved" / "existing.yml"
    existing.unlink()
    dest.symlink_to(tmp / "saved")
    run(fail=True)
    assert not existing.exists()
    dest.unlink()
    add("other", SOURCE)
    dest.mkdir(mode=0o700)
    (dest / "existing.yaml").write_text("other: true\n")
    (dest / "other").mkdir()
    assert "同名 host_vars 冲突" in run(fail=True)
    assert not list(dest.glob("*.yml"))
    shutil.rmtree(dest)
    key.chmod(0o644)
    run(fail=True)
    key.chmod(0o600)
    key.write_text("\n")
    run(fail=True)
    assert not dest.exists()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        test(Path(work).resolve())
    print("本地导入测试通过")
