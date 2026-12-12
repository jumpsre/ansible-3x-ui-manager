"""Isolate the actual playbook, SQLite, fake systemd and synthetic Linux /proc."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from roles.xui_config.library.xui_config import KEY, Problem, enforce, parse, template

SECRET = "fake-private-material"
original = {
    "outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "UseIPv6", "userLevel": 4}},
                  {"protocol": "direct", "targetStrategy": "UseIPv4",
                   "settings": {"finalRules": [{"action": "allow"}]}},
                  {"protocol": "blackhole", "tag": SECRET}],
    "routing": {"rules": [{"ip": ["::/0"], "outboundTag": SECRET}]},
}
updated = enforce(original)
assert updated["routing"] == original["routing"] and enforce(updated) == updated
assert updated["outbounds"][2] == original["outbounds"][2]
assert updated["outbounds"][0]["settings"]["userLevel"] == 4
for out in updated["outbounds"][:2]:
    assert out["streamSettings"]["sockopt"]["domainStrategy"] == "ForceIPv4"
    assert out["settings"]["finalRules"][0] == {"action": "block", "ip": ["::/0"]}
for bad in ({"protocol": "blackhole"}, {"sendThrough": "::1"}, {"settings": {"redirect": "[::1]:80"}},
            {"streamSettings": {"sockopt": {"dialerProxy": "chain"}}},
            {"proxySettings": {"tag": "chain"}}, {"Settings": {}}, {"TargetStrategy": "UseIPv6"}):
    try:
        enforce({"outbounds": [{"protocol": "freedom", **bad}]})
    except Problem:
        pass
    else:
        raise AssertionError(bad)
try:
    parse('{"outbounds":[],"outbounds":[]}')
except Problem:
    pass
else:
    raise AssertionError("duplicate")
assert enforce(template(None))["outbounds"][0]["settings"]["finalRules"][1]["ip"] == ["geoip:private"]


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
    result = subprocess.run(args, cwd=base, capture_output=True, text=True, timeout=90, env={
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
    # 只替换临时副本的固定路径，生产模块不提供伪造 /proc 或执行任意程序的开关。
    role = Path("roles/xui_config")
    shutil.copytree(ROOT / role, base / role)
    module = base / role / "library/xui_config.py"
    code = module.read_text()
    for old, new in [("/usr/local/x-ui", base), ("/etc/x-ui/x-ui.db", base / "x-ui.db"),
                     ("/var/lib/xui-private", base / "private"), ("/proc", base / "proc")]:
        code = code.replace(f'Path("{old}")', f'Path("{new}")')
    code = code.replace("time.sleep(1)", "time.sleep(0.01)").replace("range(20)", "range(3)")
    module.write_text(code)
    (base / "local.yml").write_text(json.dumps({"xui": {"vars": {
        "ansible_connection": "local", "ansible_become": False, "ansible_python_interpreter": sys.executable},
        "hosts": {"one": {}, "two": {"xui_service": "second"}}}}))
    db = sqlite3.connect(base / "x-ui.db")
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
    raw=db.execute("SELECT value FROM settings WHERE key='xrayTemplateConfig'").fetchone()[0]
    if os.getenv("BROKEN") or (os.getenv("FAIL") and "ForceIPv4" in raw):
        sys.exit(1)
    file=Path("proc/20/task/20/children")
    file.write_text(str(int(file.read_text())+1))
    if not os.getenv("STALE") or "ForceIPv4" not in raw:
        Path("bin/config.json").write_text(raw)
''')
    # 临时目录中只有角色私有模块，直接调用角色也应加载该副本。
    (base / "role.yml").write_text(json.dumps([{
        "hosts": "xui", "gather_facts": False, "roles": ["xui_config"],
    }]))
    output = run(None, play="role.yml")
    assert "运行快照" in output and str(module) in output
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
    events = base / "events"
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
    (proc / "net/tcp6").unlink()
    assert "无法判断" in run("subscription", False)
    assert "restart" not in events.read_text()
    db.close()
