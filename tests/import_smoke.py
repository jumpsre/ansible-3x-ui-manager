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
    shutil.copytree(ROOT / "roles/xui_import", project / "roles/xui_import")
    cfg = project / "ansible.cfg"
    cfg.write_text("[defaults]\nretry_files_enabled=False\n")
    key = tmp / "key"
    key.write_text(PASSWORD + "\n")
    key.chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
    env.update(ANSIBLE_CONFIG=str(cfg), XUI_VAULT_PASSWORD_FILE=str(key))
    hosts = {}

    def add(name, data):
        src = tmp / f"source{len(hosts)}"
        src.write_bytes(data.replace("\n", "\r\n").encode())
        hosts[name] = dict(ansible_connection="local", ansible_python_interpreter=sys.executable,
                           xui_install_result=str(src))
        return src

    def run(*args, fail=False):
        (inventory / "test.yml").write_text(yaml.safe_dump({"xui": {"hosts": hosts}}))
        proc = subprocess.run(["ansible-playbook", "-i", "inventory/test.yml", "import.yml",
                               "--diff", "-vvv", *args], cwd=project, capture_output=True,
                              env=dict(env, ANSIBLE_VARS_ENABLED=""), text=True, timeout=120)
        output = proc.stdout + proc.stderr
        for secret in (PASSWORD, PATH, TOKEN, "FakeUserMarker", "FakePassMarker", "ui.example"):
            assert secret not in output and base64.b64encode(secret.encode()).decode() not in output
        assert not (project / "executed").exists()
        assert (proc.returncode != 0) == fail, output[-1800:]
        return output

    first = add("ui1", SOURCE)
    add("ui2", SOURCE.replace("https://ui.example:2053", "http://127.0.0.1")
        .replace(PATH, "/").replace(TOKEN, "true"))
    add("excluded", SOURCE)
    selected = ["--limit", "ui1,ui2"]
    run("--syntax-check")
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
    add("../escape", SOURCE)
    add("good", SOURCE)
    run(fail=True)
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
    run(fail=True)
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
