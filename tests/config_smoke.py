"""Exercise the actual roles against loopback HTTP and synthetic Linux process evidence."""
import json
from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]

SECRET = "fake-private-material"
original = {
    "outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "UseIPv6", "userLevel": 4}},
                  {"protocol": "direct", "targetStrategy": "UseIPv4",
                   "settings": {"finalRules": [{"action": "allow"}]}},
                  {"protocol": "blackhole", "tag": SECRET}],
    "test": "中文 'test\n.shell false\n{{ 7 * 7 }} $HOME",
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


def run(op="inspect", ok=True, check=False, both=False, play="config.yml", extra=None, **opts):
    args = ["ansible-playbook", "-i", "local.yml", play, "--diff", "-vvv"]
    if op:
        args += ["-e", "xui_operation=" + op]
    for item in (extra or ()):
        args += ["-e", item]
    if check:
        args.append("--check")
    if not both:
        args += ["--limit", "one"]
    result = subprocess.run(args, cwd=base, capture_output=True, text=True, timeout=240, env={
        **os.environ, "PATH": str(base) + ":" + os.environ["PATH"], "ANSIBLE_NOCOLOR": "1", "ANSIBLE_PIPELINING": "1",
        "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"), **opts})
    output = result.stdout + result.stderr
    assert SECRET not in output and "private-path" not in output
    assert "未知步骤" not in output, f"Found 未知步骤 in output:\n{output[-2400:]}"
    assert (result.returncode == 0) == ok, output[-2400:]
    print("PASS", op, ok, check, opts, flush=True)
    return output


def ports(*items):
    (proc / "net/tcp").write_text("header inode\n" + "".join(
        f"0: 0100007F:{port:04X} 0 0A 0 0 0 0 0 {inode}\n" for port, inode in items))


url = "https://test.invalid/?foo=bar&key=" + SECRET
events = []
version = "3.12.0"
core = "26.11.9"
settings = dict(subEnable=True, subPort=2096, webPort=2053)
mode = ""
core_state = "running"
saved = original


class Panel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        global saved
        endpoint = self.path.removeprefix("/private-path/panel/api/")
        events.append(endpoint)
        assert self.headers["Authorization"] == "Bearer " + SECRET
        ok = mode != "rejected"
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/wrong")
            self.end_headers()
            return
        if mode == "deny":
            self.send_error(401, SECRET)
            return
        if endpoint == "server/status":
            assert self.command == "GET"
            obj = dict(panelVersion=version, xray=dict(version=core, state=core_state))
        elif endpoint == "setting/all":
            obj = settings
        elif endpoint == "xray/":
            if mode == "race" and events.count(endpoint) == 2:
                saved = dict(saved, other=1)
            obj = json.dumps(dict(xraySetting=saved, outboundTestUrl=url, inboundTags=[]))
        else:
            assert endpoint == "xray/update"
            data = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            assert data["outboundTestUrl"] == [url]
            saved = json.loads(data["xraySetting"][0])
            obj = None
            if mode in ("partial", "concurrent") and events.count(endpoint) == 1:
                ok = False
                if mode == "concurrent":
                    saved["other"] = 2
            elif mode != "stale":
                runtime.write_text(json.dumps(dict(saved, inbounds=[])))
        assert (self.command == "GET") == (endpoint == "server/status")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(dict(success=ok, obj=obj, msg=SECRET)).encode())

    do_POST = do_GET


with HTTPServer(("127.0.0.1", 0), Panel) as panel, tempfile.TemporaryDirectory() as temp:
    Thread(target=panel.serve_forever, daemon=True).start()
    base = Path(temp).resolve()
    proc = base / "proc/20"
    for d in ("bin", "proc/20/fd", "proc/20/net", "proc/20/task/20"):
        (base / d).mkdir(parents=True)
    shutil.copy(ROOT / "config.yml", base)
    shutil.copytree(ROOT / "roles", base / "roles")
    for role in ("xui_config", "xui_api"):
        paths = base / "roles" / role / "vars/main.yml"
        code = paths.read_text()
        for old, new in [("/usr/local/x-ui", base), ("/var/lib/xui-private", base / "private"),
                         ("/proc", base / "proc")]:
            code = code.replace(old, str(new))
        paths.write_text(code)
    (base / "local.yml").write_text(json.dumps({"xui": {"vars": {
        "xui_api_origin": f"http://127.0.0.1:{panel.server_port}", "xui_api_base_path": "/private-path/",
        "xui_api_token": SECRET, "ansible_connection": "local", "ansible_python_interpreter": sys.executable},
        "hosts": {"one": {}, "two": {}}}}))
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
    script(base / "systemctl", """
import sys
assert sys.argv[1] in ("show", "is-active")
print(20 if sys.argv[1] == "show" else "active")
""")
    ports((2053, 12), (2096, 13))
    inventory = base / "local.yml"
    valid = inventory.read_text()
    for key, value in (("xui_api_origin", "http://example.invalid"),
                       ("xui_api_token", ""), ("xui_api_base_path", "/../private-path/")):
        invalid = json.loads(valid)
        invalid["xui"]["vars"][key] = value
        inventory.write_text(json.dumps(invalid))
        run("status", ok=False, check=True)
        assert not events
    inventory.write_text(valid)
    assert "xui_operation 必须是" in run("invalid", ok=False)
    assert not events
    for core_state, label in (("stop", "已停止"), ("error", "异常"), ("running", "运行中")):
        assert f'"核心状态": "{label}"' in run("status")
    run()
    run("ipv4", check=True)
    run("export", check=True)
    assert set(events) == {"server/status"} and not (base / "private").exists()
    run("export")
    exported, = (base / "private").glob("export-*")
    assert exported.stat().st_mode & 0o777 == 0o600
    assert json.loads(exported.read_text())["runtime"]["test"] == original["test"]
    events.clear()
    output = run("subscription", ok=False, check=True)
    assert "TASK [xui_subscription : 显示订阅检测结果]" in output
    assert "fatal: [one]: FAILED!" in output
    assert "订阅服务已开启（订阅端口：2096）" in output
    assert "无法判断订阅状态" not in output
    assert events == ["server/status", "setting/all"]
    settings["subEnable"] = False
    events.clear()
    # 即使伪 /proc 中仍保留 2096 监听，订阅检测仅依据 subEnable 开关，不受端口监听影响。
    sub_off = run("subscription")
    assert "ok: [one]" in sub_off
    assert "订阅服务已关闭（订阅端口：2096）" in sub_off
    assert "FAILED!" not in sub_off
    assert events == ["server/status", "setting/all"]
    events.clear()
    sub_batch_off = run("subscription", both=True)
    assert "ok: [one]" in sub_batch_off and "ok: [two]" in sub_batch_off
    assert "订阅服务已关闭（订阅端口：2096）" in sub_batch_off
    assert "FAILED!" not in sub_batch_off
    settings["subEnable"] = "false"
    sub_fail = run("subscription", ok=False)
    assert "无法判断订阅状态" in sub_fail
    assert "setting/all 缺少布尔型 subEnable 字段" in sub_fail
    settings["subEnable"] = False
    for mode, expected_diag in (
        ("deny", "返回 HTTP 401（认证失败）"),
        ("redirect", "返回重定向（HTTP 302"),
        ("rejected", "业务状态 success 不为 true"),
    ):
        events.clear()
        status_fail = run("status", ok=False)
        assert expected_diag in status_fail
        assert events == ["server/status"]
    mode = ""
    run("ipv4")
    assert saved == updated
    backup, = (base / "private").glob("backup-*")
    assert json.loads(backup.read_text()) == dict(original=original, applied=updated, outboundTestUrl=url)
    assert backup.stat().st_mode & 0o777 == 0o600
    events.clear()
    run("ipv4")
    assert "xray/update" not in events
    for mode, writes, statuses in (("race", 0, 2), ("partial", 2, 3), ("stale", 2, 4), ("concurrent", 1, 2)):
        saved = original
        runtime.write_text(json.dumps(original))
        events.clear()
        output = run("ipv4", ok=False, both=True)
        assert events.count("xray/update") == writes and events.count("server/status") == statuses
        if writes == 2:
            assert saved == original and "已回滚" in output
        else:
            assert "other" in saved
    version, core, mode, saved = "3.4.2", "26.6.27", "", original
    script(base / "x-ui", 'print("3.4.2")')
    run("ipv4", XRAY=core)
    legacy_updated = deepcopy(updated)
    for direct in legacy_updated["outbounds"][:2]:
        direct["settings"]["domainStrategy"] = "ForceIPv4"
    assert saved == legacy_updated
    assert json.loads(runtime.read_text())["outbounds"] == saved["outbounds"]
    events.clear()
    run("ipv4", XRAY=core)
    assert "xray/update" not in events
    version, core, mode = "3.12.0", "26.11.9", ""
    script(base / "x-ui", 'print("3.12.0")')
    multi_inv = json.loads(valid)
    common_vars = multi_inv["xui"].pop("vars")
    two_vars = {k: v for k, v in common_vars.items() if k != "xui_api_token"}
    multi_inv["xui"]["hosts"] = {"one": dict(common_vars), "two": two_vars}
    try:
        inventory.write_text(json.dumps(multi_inv))
        status_multi = run("status", ok=False, both=True)
        assert "缺少面板 API 连接变量" in status_multi and "核心状态" in status_multi
    finally:
        inventory.write_text(valid)

    # ipv4_check 只读核查回归：各种 ForceIPv4 写法绿灯、非 ForceIPv4/缺失/冲突红灯、同批隔离、不写接口/不备份与异常兜底。
    before_private = sorted(p.name for p in (base / "private").iterdir())
    runtime_ok_sockopt = dict(updated, inbounds=[{"tag": SECRET}])
    runtime_ok_settings_ds = {
        "outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "ForceIPv4", "finalRules": [{"action": "allow"}]}},
                      {"protocol": "blackhole", "tag": SECRET}],
        "inbounds": [{"tag": SECRET}],
    }
    runtime_ok_settings_ts = {
        "outbounds": [{"protocol": "direct", "settings": {"targetStrategy": "ForceIPv4"}}],
        "inbounds": [{"tag": SECRET}],
    }
    runtime_ok_out_ts = {
        "outbounds": [{"protocol": "freedom", "targetStrategy": "ForceIPv4"},
                      {"protocol": "wireguard", "tag": SECRET}],
        "inbounds": [{"tag": SECRET}],
    }

    for cfg, expected_hint in (
        (runtime_ok_sockopt, "含首条 ::/0 拦截"),
        (runtime_ok_settings_ds, "settings.domainStrategy=ForceIPv4"),
        (runtime_ok_settings_ts, "settings.targetStrategy=ForceIPv4"),
        (runtime_ok_out_ts, "out.targetStrategy=ForceIPv4"),
    ):
        runtime.write_text(json.dumps(cfg))
        for check_flag in (False, True):
            events.clear()
            chk_ok = run("ipv4_check", check=check_flag)
            assert "ok: [one]" in chk_ok and "出站规则已设置 ForceIPv4" in chk_ok
            assert expected_hint in chk_ok and "FAILED!" not in chk_ok
            assert events == ["server/status"]

    runtime.write_text(json.dumps(runtime_ok_settings_ds))
    events.clear()
    chk_batch_ok = run("ipv4_check", both=True)
    assert "ok: [one]" in chk_batch_ok and "ok: [two]" in chk_batch_ok and "FAILED!" not in chk_batch_ok
    assert events == ["server/status", "server/status"]

    # 不限定核心版本配对（3.12.0 + 26.6.27 仍可正常只读核查）
    events.clear()
    chk_other_core = run("ipv4_check", XRAY="26.6.27")
    assert "ok: [one]" in chk_other_core and "出站规则已设置 ForceIPv4" in chk_other_core

    bad_asis = {"outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "AsIs"}}], "inbounds": [{"tag": SECRET}]}
    bad_useipv4 = {"outbounds": [{"protocol": "direct", "targetStrategy": "UseIPv4"}], "inbounds": [{"tag": SECRET}]}
    bad_unset = {"outbounds": [{"protocol": "freedom", "settings": {"finalRules": [{"action": "allow"}]}}], "inbounds": [{"tag": SECRET}]}
    bad_conflict = {
        "outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "AsIs"},
                       "streamSettings": {"sockopt": {"domainStrategy": "ForceIPv4"}}}],
        "inbounds": [{"tag": SECRET}],
    }
    bad_mixed_direct = {
        "outbounds": [{"protocol": "freedom", "settings": {"domainStrategy": "ForceIPv4"}},
                      {"protocol": "direct", "settings": {"domainStrategy": "AsIs"}}],
        "inbounds": [{"tag": SECRET}],
    }
    bad_no_direct = {"outbounds": [{"protocol": "blackhole", "tag": SECRET}], "inbounds": [{"tag": SECRET}]}

    for cfg, expected_reason in (
        (bad_asis, "settings.domainStrategy=AsIs"),
        (bad_useipv4, "out.targetStrategy=UseIPv4"),
        (bad_unset, "未设置 ForceIPv4"),
        (bad_conflict, "存在非 ForceIPv4 冲突策略"),
        (bad_mixed_direct, "settings.domainStrategy=AsIs"),
        (bad_no_direct, "缺少显式直连出站"),
    ):
        runtime.write_text(json.dumps(cfg))
        events.clear()
        bad_out = run("ipv4_check", ok=False)
        assert "fatal: [one]: FAILED!" in bad_out
        assert "出站规则未设置 ForceIPv4" in bad_out and expected_reason in bad_out
        assert "读取、校验或备份失败" not in bad_out
        assert events == ["server/status"]

    runtime.write_text(json.dumps(bad_unset))
    events.clear()
    bad_batch = run("ipv4_check", ok=False, both=True)
    assert "fatal: [one]: FAILED!" in bad_batch and "fatal: [two]: FAILED!" in bad_batch
    assert bad_batch.count("出站规则未设置 ForceIPv4") >= 2

    core = "26.11.9"
    mode = "deny"
    events.clear()
    api_err = run("ipv4_check", ok=False)
    assert "读取、校验或备份失败" in api_err and "返回 HTTP 401" in api_err
    assert "出站规则未设置 ForceIPv4" not in api_err
    mode = ""

    if os.geteuid() != 0:
        runtime.chmod(0o000)
        try:
            perm_err = run("ipv4_check", ok=False)
            assert "读取、校验或备份失败" in perm_err and "出站规则未设置 ForceIPv4" not in perm_err
        finally:
            runtime.chmod(0o600)

    runtime.write_text(json.dumps(runtime_ok_settings_ds))
    try:
        inventory.write_text(json.dumps(multi_inv))
        chk_mixed = run("ipv4_check", ok=False, both=True)
        assert "ok: [one]" in chk_mixed and "出站规则已设置 ForceIPv4" in chk_mixed
        assert "缺少面板 API 连接变量" in chk_mixed
    finally:
        inventory.write_text(valid)

    assert sorted(p.name for p in (base / "private").iterdir()) == before_private

    # xui_ipv4_fix 参数校验：非法布尔值拦截、非 ipv4_check 操作传 true 拦截、显式 false 保持只读红灯。
    for bad_fix in (
        "xui_ipv4_fix=yes_please",
        "xui_ipv4_fix=1",
        '{"xui_ipv4_fix": 123}',
        '{"xui_ipv4_fix": " true "}',
        '{"xui_ipv4_fix": " false "}',
    ):
        events.clear()
        bad_fix_out = run("ipv4_check", ok=False, check=True, extra=[bad_fix])
        assert "xui_ipv4_fix 必须是布尔值" in bad_fix_out
        assert not events
    for other_op in ("status", "inspect", "export", "ipv4", "subscription"):
        events.clear()
        bad_op_out = run(other_op, ok=False, check=True, extra=["xui_ipv4_fix=true"])
        assert "xui_ipv4_fix 必须是布尔值" in bad_op_out
        assert not events

    runtime.write_text(json.dumps(bad_unset))
    events.clear()
    explicit_false_out = run("ipv4_check", ok=False, extra=["xui_ipv4_fix=false"])
    assert "fatal: [one]: FAILED!" in explicit_false_out
    assert "出站规则未设置 ForceIPv4" in explicit_false_out
    assert events == ["server/status"]
    assert sorted(p.name for p in (base / "private").iterdir()) == before_private

    # xui_ipv4_fix=true 配合 --check：未开启节点只预测计划（changed=true），不备份不写接口；已合规节点 ok 跳过。
    runtime.write_text(json.dumps(original))
    events.clear()
    fix_check_out = run("ipv4_check", check=True, extra=["xui_ipv4_fix=true"])
    assert "changed: [one]" in fix_check_out
    assert "备份并由面板应用" in fix_check_out
    assert "FAILED!" not in fix_check_out
    assert events == ["server/status"]
    assert sorted(p.name for p in (base / "private").iterdir()) == before_private

    runtime.write_text(json.dumps(runtime_ok_settings_ds))
    events.clear()
    fix_check_ok = run("ipv4_check", check=True, extra=["xui_ipv4_fix=true"])
    assert "ok: [one]" in fix_check_ok
    assert "无需修改" in fix_check_ok
    assert "changed:" not in fix_check_ok
    assert events == ["server/status"]

    # xui_ipv4_fix=true 正式执行：已通过 settings.domainStrategy=ForceIPv4 合规的节点跳过，不做备份、不调 POST xray/。
    events.clear()
    fix_skip_ok = run("ipv4_check", extra=['{"xui_ipv4_fix": true}'])
    assert "ok: [one]" in fix_skip_ok
    assert "出站规则已设置 ForceIPv4" in fix_skip_ok and "无需修改" in fix_skip_ok
    assert "xray/" not in events and "xray/update" not in events
    assert sorted(p.name for p in (base / "private").iterdir()) == before_private

    # 混合批量（3.12.0）：one 未开启被修复并生成 1 份备份，two 随后检测到已合规自动跳过（不再备份或写接口）。
    saved = original
    runtime.write_text(json.dumps(dict(original, inbounds=[{"tag": SECRET}])))
    events.clear()
    fix_batch_312 = run("ipv4_check", both=True, extra=["xui_ipv4_fix=true"])
    assert "changed: [one]" in fix_batch_312
    assert "已应用 ForceIPv4 出站策略并通过复核" in fix_batch_312
    assert "ok: [two]" in fix_batch_312 and "无需修改" in fix_batch_312
    assert "FAILED!" not in fix_batch_312
    assert saved == updated
    assert events.count("xray/update") == 1
    assert events.count("xray/") == 3
    after_312_private = sorted(p.name for p in (base / "private").iterdir())
    new_backups_312 = [n for n in after_312_private if n not in before_private]
    assert len(new_backups_312) == 1
    assert json.loads((base / "private" / new_backups_312[0]).read_text()) == dict(
        original=original, applied=updated, outboundTestUrl=url
    )

    # 同一模板的两个直连分别模拟 jp01 旧写法与旧表单原样保存后仅剩 socket 的情况。
    version, core, mode = "3.4.2", "26.6.27", ""
    script(base / "x-ui", 'print("3.4.2")')
    legacy_source = deepcopy(updated)
    legacy_source["outbounds"][0]["settings"]["targetStrategy"] = "ForceIPv4"
    saved = legacy_source
    runtime.write_text(json.dumps(dict(saved, inbounds=[{"tag": SECRET}])))
    for extra in ([], ["xui_ipv4_fix=false"]):
        events.clear()
        assert "出站规则已设置 ForceIPv4" in run("ipv4_check", extra=extra, XRAY=core)
        assert events == ["server/status"]
    fix = ["xui_ipv4_fix=true"]
    # 单独预演只有 socket 的节点，避免另一个出口上的 targetStrategy 掩盖误跳过。
    for source in (updated, legacy_source):
        runtime.write_text(json.dumps(source))
        events.clear()
        preview = run("ipv4_check", check=True, extra=fix, XRAY=core)
        assert "changed: [one]" in preview and "无需修改" not in preview
        assert events == ["server/status"] and saved == legacy_source
        assert sorted(p.name for p in (base / "private").iterdir()) == after_312_private

    # 同 PID 热更新后磁盘仍旧，须失败并条件回滚；模板已迁移但磁盘仍旧也不能报成功。
    mode = "stale"
    events.clear()
    failure = run("ipv4_check", ok=False, both=True, extra=fix, XRAY=core)
    assert "已回滚" in failure and saved == legacy_source and events.count("xray/update") == 2
    saved = legacy_updated
    events.clear()
    drift = run("ipv4_check", ok=False, extra=fix, XRAY=core)
    assert "核对运行配置与持久模板是否一致" in drift and "xray/update" not in events

    mode, saved = "", legacy_source
    before_migration = set((base / "private").glob("backup-*"))
    events.clear()
    fix_342 = run("ipv4_check", extra=fix, XRAY=core)
    assert "changed: [one]" in fix_342 and "已应用 ForceIPv4 出站策略并通过复核" in fix_342
    assert saved == legacy_updated and json.loads(runtime.read_text())["outbounds"] == saved["outbounds"]
    assert events.count("xray/update") == 1 and events.count("xray/") == 3
    migration_backup, = set((base / "private").glob("backup-*")) - before_migration
    assert json.loads(migration_backup.read_text()) == dict(original=legacy_source, applied=saved, outboundTestUrl=url)
    after_342_private = sorted(p.name for p in (base / "private").iterdir())

    events.clear()
    fix_342_skip = run("ipv4_check", extra=fix, XRAY=core)
    assert "无需修改" in fix_342_skip and "changed:" not in fix_342_skip
    assert events == ["server/status"]
    assert sorted(p.name for p in (base / "private").iterdir()) == after_342_private

    # 不支持的版本组合与写失败条件恢复停批（serial: 1 阻断后续节点 two）。
    version, core, mode = "3.12.0", "26.6.27", ""
    script(base / "x-ui", 'print("3.12.0")')
    runtime.write_text(json.dumps(original))
    events.clear()
    bad_ver_fix = run("ipv4_check", ok=False, both=True, extra=["xui_ipv4_fix=true"], XRAY=core)
    assert "面板与核心的版本组合不受支持" in bad_ver_fix
    assert events == ["server/status"]
    assert sorted(p.name for p in (base / "private").iterdir()) == after_342_private

    version, core, mode, saved = "3.12.0", "26.11.9", "partial", original
    runtime.write_text(json.dumps(original))
    events.clear()
    partial_fix = run("ipv4_check", ok=False, both=True, extra=["xui_ipv4_fix=true"])
    assert saved == original and "已回滚" in partial_fix
    assert events.count("xray/update") == 2 and events.count("server/status") == 3

    panel.shutdown()
    print("PASS API")
