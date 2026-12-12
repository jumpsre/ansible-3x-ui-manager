"""Isolate the actual playbook, SQLite, fake systemd and synthetic Linux /proc."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
KEY = "xrayTemplateConfig"

parser = argparse.ArgumentParser()
parser.add_argument("--suite", choices=["config", "subscription", "sqlite"])
suite = parser.parse_args().suite

SECRET = "fake-private-material"
original = {
    "outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "UseIPv6", "userLevel": 4}},
                  {"protocol": "direct", "targetStrategy": "UseIPv4",
                   "settings": {"finalRules": [{"action": "allow"}]}},
                  {"protocol": "blackhole", "tag": SECRET}],
    "test": "中文 '); DROP TABLE settings; --\n.shell false\n{{ 7 * 7 }} $HOME",
    "routing": {"rules": [{"ip": ["::/0"], "outboundTag": SECRET}]},
}
updated = json.loads(json.dumps(original))
for out in updated["outbounds"][:2]:
    out.pop("targetStrategy", None)
    out["settings"].pop("domainStrategy", None)
    out["settings"].setdefault("finalRules", []).insert(0, {"action": "block", "ip": ["::/0"]})
    out["streamSettings"] = {"sockopt": {"domainStrategy": "ForceIPv4"}}


def script(path, text):
    path.write_text("#!" + sys.executable + "\n" + text)
    path.chmod(0o700)


def run(op="inspect", ok=True, check=False, both=False, play="config.yml", **opts):
    args = ["ansible-playbook", "-i", "local.yml", play, "--diff", "-vvv"]
    if op:
        args += ["-e", "xui_operation=" + op]
    if check:
        args.append("--check")
    if not both:
        args += ["--limit", "one"]
    result = subprocess.run(args, cwd=base, capture_output=True, text=True, timeout=240, env={
        **os.environ, "PATH": str(base) + ":" + os.environ["PATH"], "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"), **opts})
    output = result.stdout + result.stderr
    assert SECRET not in output
    assert (result.returncode == 0) == ok, output
    print("PASS", op, ok, check, opts, flush=True)
    return output


def ports(*items):
    (proc / "net/tcp").write_text("header inode\n" + "".join(
        f"0: 0100007F:{port:04X} 0 0A 0 0 0 0 0 {inode}\n" for port, inode in items))


def switch(value):
    with db:
        db.execute("DELETE FROM settings WHERE key='subEnable'")
        if value is not None:
            db.execute("INSERT INTO settings VALUES ('subEnable',?)", (value,))


def stored():
    return db.execute("SELECT value FROM settings WHERE key=?", (KEY,)).fetchone()[0]


with tempfile.TemporaryDirectory() as temp:
    base = Path(temp).resolve()
    proc = base / "proc/20"
    for d in ("bin", "proc/20/fd", "proc/20/net", "proc/20/task/20"):
        (base / d).mkdir(parents=True)
    shutil.copy(ROOT / "config.yml", base)
    # 只替换临时副本的固定路径，生产角色不提供伪造 /proc 或执行任意程序的开关。
    role = Path("roles/xui_config")
    shutil.copytree(ROOT / role, base / role)
    paths = base / role / "vars/main.yml"
    code = paths.read_text()
    for old, new in [("/usr/local/x-ui", base), ("/etc/x-ui/x-ui.db", base / "x-ui.db"),
                     ("/var/lib/xui-private", base / "private"), ("/proc", base / "proc")]:
        code = code.replace(old, str(new))
    paths.write_text(code)
    (base / "local.yml").write_text(json.dumps({"xui": {"vars": {
        "ansible_connection": "local", "ansible_become": False, "ansible_python_interpreter": sys.executable},
        "hosts": {"one": {}, "two": {"xui_service": "second"}}}}))
    db = sqlite3.connect(base / "x-ui.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE settings(key TEXT, value TEXT)")
    with db:
        db.execute("INSERT INTO settings VALUES (?,?)", (KEY, json.dumps(original)))
        db.execute("INSERT INTO settings VALUES ('untouched',?)", (SECRET,))
    runtime = base / "bin/config.json"
    runtime.write_text(json.dumps(dict(original, inbounds=[{"tag": SECRET}])))
    script(base / "x-ui", 'print("3.12.0")')
    script(base / "bin/xray-linux-amd64", '''
import os, sys, json
if sys.argv[1]=="version":
    print("Xray", os.getenv("XRAY", "26.11.9"))
else:
    json.load(sys.stdin)
    print("fake-private-material")
    sys.exit(int(os.getenv("INVALID", "0")))
''')
    (proc / "environ").write_bytes(b"")
    (proc / "exe").symlink_to(base / "x-ui")
    (proc / "cwd").symlink_to(base)
    (proc / "fd/1").symlink_to(base / "x-ui.db")
    for inode in (12, 13):
        (proc / f"fd/{inode}").symlink_to(f"socket:[{inode}]")
    (proc / "net/tcp6").write_text("header inode\n")
    child = proc / "task/20/children"
    child.write_text("30")
    for pid in range(30, 39):
        folder = base / "proc" / str(pid)
        folder.mkdir()
        (folder / "fd").mkdir()
        (folder / "fd/9").symlink_to("socket:[9]")
        (folder / "net").mkdir()
        (folder / "net/tcp").write_text("header inode\n0: 0100007F:F545 0 0A 0 0 0 0 0 9\n")
        (folder / "net/tcp6").write_text("header inode\n")
        (folder / "exe").symlink_to(base / "bin/xray-linux-amd64")
        (folder / "cwd").symlink_to(base)
        (folder / "cmdline").write_bytes(b"xray\0-c\0bin/config.json\0")
    script(base / "systemctl", '''
from pathlib import Path
import json, os, sqlite3, sys
with open("events","a") as log:
    print(sys.argv[1],sys.argv[-1],file=log)
if sys.argv[1]=="show":
    print(20)
elif sys.argv[1]=="is-active":
    print("active")
else:
    assert sys.argv[1]=="restart"
    db=sqlite3.connect("x-ui.db")
    row=db.execute("SELECT value FROM settings WHERE key='xrayTemplateConfig'").fetchone()
    raw=row[0] if row else Path("roles/xui_config/vars/default.json").read_text()
    if os.getenv("RACE_AFTER"):
        with db:
            db.execute("UPDATE settings SET value='concurrent' WHERE key='xrayTemplateConfig'")
        sys.exit(1)
    if os.getenv("BROKEN") or (os.getenv("FAIL") and "ForceIPv4" in raw):
        sys.exit(1)
    file=Path("proc/20/task/20/children")
    file.write_text(str(int(file.read_text())+1))
    if not os.getenv("STALE") or "ForceIPv4" not in raw:
        Path("bin/config.json").write_text(raw)
''')
    # 外部剧本也能直接复用完整角色。
    (base / "role.yml").write_text(json.dumps([{
        "hosts": "xui", "gather_facts": False, "roles": ["xui_config"],
    }]))
    events = base / "events"

    def configuration():
        output = run(None, play="role.yml")
        assert "运行快照" in output
        assert "运行快照" in run(None)
        snapshot = runtime.read_bytes()
        runtime.write_text(json.dumps(updated))
        assert "漂移" in run("ipv4", False)
        runtime.write_bytes(snapshot)
        assert "changed=1" in run("export", check=True)
        assert "changed=1" in run("ipv4", check=True)
        for flags in ({"XRAY": "26.1.1"}, {"INVALID": "1"}):
            run("ipv4", False, **flags)
        assert not (base / "private").exists() and stored() == json.dumps(original)
        run("export")
        store = base / "private"
        export = next(store.glob("export-*"))
        assert json.loads(export.read_bytes()) == {"runtime": json.loads(runtime.read_bytes()), "template": original}
        assert store.stat().st_mode & 0o777 == 0o700 and export.stat().st_mode & 0o777 == 0o600
        assert "已回滚" in run("ipv4", False, both=True, FAIL="1")
        assert stored() == json.dumps(original) and child.read_text() == "31"
        assert "second.service" not in events.read_text()
        assert "已回滚" in run("ipv4", False, STALE="1")
        assert stored() == json.dumps(original)
        assert "回滚未确认" in run("ipv4", False, BROKEN="1")
        assert stored() == json.dumps(original)
        assert "changed=1" in run("ipv4")
        assert json.loads(stored()) == updated and json.loads(runtime.read_bytes()) == updated
        assert "changed=0" in run("ipv4")
        assert child.read_text() == "34" and len(list(store.glob("backup-*"))) == 4
        assert db.execute("SELECT value FROM settings WHERE key='untouched'").fetchone()[0] == SECRET
        for backup in store.glob("backup-*"):
            data = json.loads(backup.read_bytes())
            assert data["original"] == json.dumps(original) and json.loads(data["applied"]) == updated
            assert backup.stat().st_mode & 0o777 == 0o600

    def subscription():
        events.write_text("")
        # 订阅检测不依赖 Xray，覆盖缺失、配置与监听冲突、同端口其他进程和权限证据不足。
        runtime.unlink()
        ports((2053, 12))
        for value in (None, "bad", "true"):
            switch(value)
            assert "无法判断" in run("subscription", False)
        switch("false")
        assert "已关闭" in run("subscription", check=True)
        assert "已关闭" in run("subscription", play="role.yml", both=True)
        assert "show second.service" in events.read_text()
        with db:
            db.execute("INSERT INTO settings VALUES ('subPort','2053')")
        assert "无法判断" in run("subscription", False)
        with db:
            db.execute("DELETE FROM settings WHERE key='subPort'")
        ports((2053, 12), (2096, 13))
        assert "无法判断" in run("subscription", False)
        switch("true")
        assert "已开启" in run("subscription")
        ports((2053, 12), (2096, 99))
        assert "无法判断" in run("subscription", False)
        switch("false")
        assert "无法判断" in run("subscription", False)
        (proc / "environ").write_bytes(b"XUI_PORT=8443\0SECRET=fake-private-material\0")
        ports((8443, 12))
        assert "已关闭" in run("subscription")
        (proc / "net/tcp6").unlink()
        assert "无法判断" in run("subscription", False)
        assert "restart" not in events.read_text()

    def sqlite_cases():
        def reset(value):
            with db:
                db.execute("DELETE FROM settings WHERE key=?", (KEY,))
                if value is not None:
                    db.execute("INSERT INTO settings VALUES (?,?)", (KEY, value))

        runtime.write_text(json.dumps(original))
        raw = json.dumps(original, indent=2, ensure_ascii=False)
        events.write_text("")
        # 缺失库必须报错且不能新建。只改变临时角色副本的 DB 位置。
        paths.write_text(code.replace(str(base / "x-ui.db"), str(base / "missing.db")))
        assert "Probe sqlite3" in run("inspect", False)
        assert not (base / "missing.db").exists()
        paths.write_text(code)
        script(base / "sqlite3", 'import sys; sys.exit(127)')
        assert "Probe sqlite3" in run("subscription", False)
        (base / "sqlite3").unlink()
        private = base / "private"
        private.mkdir(exist_ok=True)
        private.chmod(0o755)
        assert "Refuse unsafe" in run("export", False)
        assert private.stat().st_mode & 0o777 == 0o755
        private.chmod(0o700)
        for bad in ('{"outbounds":[],"outbounds":[]}', '{"outbounds":', 'null'):
            reset(bad)
            run("inspect", False)
        reset(raw)
        with db:
            db.execute("INSERT INTO settings VALUES (?,?)", (KEY, raw))
        run("inspect", False)
        reset(raw)
        # 在真正 sqlite3 CLI 获取写锁的前一刻模拟另一连接已提交的更新。
        sqlite = shutil.which("sqlite3")
        assert sqlite
        script(base / "sqlite3", f'''
import os, sqlite3, sys
if os.getenv("RACE_BEFORE") and sys.argv[-1].endswith("?mode=rw"):
    with sqlite3.connect({str(base / "x-ui.db")!r}) as db:
        db.execute("UPDATE settings SET value='concurrent' WHERE key='xrayTemplateConfig'")
os.execv({sqlite!r}, sys.argv)
''')
        assert "写入未确认" in run("ipv4", False, RACE_BEFORE="1")
        assert stored() == "concurrent"
        reset(raw)
        # 在事务提交之前破坏目标行，校验失败时整笔写入必须撤销。
        with db:
            db.execute("""CREATE TRIGGER corrupt AFTER UPDATE ON settings
                          BEGIN UPDATE settings SET value='corrupt' WHERE key=NEW.key; END""")
        assert "写入未确认" in run("ipv4", False)
        assert stored() == raw and "restart" not in events.read_text()
        with db:
            db.execute("DROP TRIGGER corrupt")
        assert "回滚未确认" in run("ipv4", False, RACE_AFTER="1")
        assert stored() == "concurrent" and events.read_text().count("restart") == 1
        assert not (base / "private/apply.lock").exists()
        reset(None)
        runtime.write_bytes((base / role / "vars/default.json").read_bytes())
        assert "已回滚" in run("ipv4", False, FAIL="1")
        assert db.execute("SELECT 1 FROM settings WHERE key=?", (KEY,)).fetchone() is None
        assert "内置默认" in run("ipv4")
        assert json.loads(stored())["outbounds"][0]["settings"]["finalRules"][1]["ip"] == ["geoip:private"]
        assert db.execute("SELECT value FROM settings WHERE key='untouched'").fetchone()[0] == SECRET

    if suite in (None, "config"):
        configuration()
    if suite in (None, "sqlite"):
        sqlite_cases()
    if suite in (None, "subscription"):
        subscription()
    db.close()
    print("All assertions passed")
