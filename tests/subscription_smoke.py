"""Exercise xui_subscription and xui_api edge cases and redacted staged diagnostics."""
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile

from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
SECRET = "fake-private-material"


def script(path, text):
    path.write_text("#!" + sys.executable + "\n" + text)
    path.chmod(0o700)


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


with tempfile.TemporaryDirectory() as temp:
    base = Path(temp).resolve()
    proc20 = base / "proc/20"
    proc21 = base / "proc/21"
    for folder in (proc20, proc21):
        for sub in ("fd", "net"):
            (folder / sub).mkdir(parents=True)
    shutil.copy(ROOT / "config.yml", base)
    shutil.copytree(ROOT / "roles", base / "roles")

    api_vars = base / "roles/xui_api/vars/main.yml"
    code = api_vars.read_text()
    for old, new in [("/usr/local/x-ui", base), ("/proc", base / "proc")]:
        code = code.replace(old, str(new))
    api_vars.write_text(code)

    script(base / "x-ui", 'import os; print(os.getenv("MOCK_BIN_VER", "3.12.0"))')
    script(base / "systemctl", """
import os, sys
assert sys.argv[1] in ("show", "is-active")
if sys.argv[1] == "show":
    pid_file = os.getenv("MOCK_PID_FILE")
    if pid_file and os.path.exists(pid_file):
        lines = open(pid_file).read().splitlines()
        val = lines.pop(0) if lines else os.getenv("MOCK_MAIN_PID", "20")
        open(pid_file, "w").write("\\n".join(lines) + ("\\n" if lines else ""))
        print(val)
    else:
        print(os.getenv("MOCK_MAIN_PID", "20"))
else:
    print(os.getenv("MOCK_ACTIVE", "active"))
""")

    real_readlink = shutil.which("readlink")
    assert real_readlink
    shim_dir = base / "shims"
    shim_dir.mkdir()
    script(shim_dir / "readlink", f"""
import os, sys
if sys.argv[1:] == [{str(proc20 / "exe")!r}] and os.getenv("MOCK_EXE_PERM") == "1":
    sys.exit(1)
os.execv({real_readlink!r}, ["readlink", *sys.argv[1:]])
""")

    for folder in (proc20, proc21):
        (folder / "environ").write_bytes(b"")
        (folder / "exe").symlink_to(base / "x-ui")
        (folder / "cwd").symlink_to(base)
        for inode in (12, 13, 14):
            (folder / f"fd/{inode}").symlink_to(f"socket:[{inode}]")
        (folder / "net/tcp6").write_text("header inode\n")

    def ports(items, folder=proc20):
        (folder / "net/tcp").write_text("header inode\n" + "".join(
            f"0: 0100007F:{port:04X} 0 0A 0 0 0 0 0 {inode}\n" for port, inode in items))

    ports([(2053, 12), (2096, 13)], proc20)
    ports([(2053, 12), (2096, 13)], proc21)

    state = {
        "events": [],
        "status_code_for": {},
        "panel_version": "3.12.0",
        "include_panel_version": True,
        "core_state": "running",
        "settings": dict(subEnable=True, subPort=2096, webPort=2053),
        "html": False,
        "success": True,
        "flip_on_second_setting": False,
    }

    def reset_state():
        state["events"].clear()
        state["status_code_for"] = {}
        state["panel_version"] = "3.12.0"
        state["include_panel_version"] = True
        state["core_state"] = "running"
        state["settings"] = dict(subEnable=True, subPort=2096, webPort=2053)
        state["html"] = False
        state["success"] = True
        state["flip_on_second_setting"] = False

    class Panel(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            endpoint = self.path.removeprefix("/private-path/panel/api/")
            state["events"].append(endpoint)
            if state["html"]:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<html><body>login {SECRET}</body></html>".encode())
                return
            forced = state["status_code_for"].get(endpoint)
            if forced == 302:
                self.send_response(302)
                self.send_header("Location", f"/login?token={SECRET}")
                self.end_headers()
                return
            if forced is not None:
                self.send_error(forced, SECRET)
                return
            if endpoint == "server/status":
                assert self.command == "GET"
                assert "Content-Type" not in self.headers
                obj = dict(xray=dict(version="26.11.9", state=state["core_state"]))
                if state["include_panel_version"]:
                    obj["panelVersion"] = state["panel_version"]
            elif endpoint == "setting/all":
                assert self.command == "POST"
                obj = dict(state["settings"])
                if state["flip_on_second_setting"] and state["events"].count("setting/all") == 2:
                    obj["subEnable"] = not obj["subEnable"]
            else:
                self.send_error(404, "not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(dict(success=state["success"], obj=obj, msg=SECRET)).encode())

        do_POST = do_GET

    cert_file = base / "cert.pem"
    key_file = base / "key.pem"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key_file), "-out", str(cert_file), "-days", "1",
        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
    ], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    http_server = HTTPServer(("127.0.0.1", 0), Panel)
    https_server = HTTPServer(("127.0.0.1", 0), Panel)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    https_server.socket = ctx.wrap_socket(https_server.socket, server_side=True)

    Thread(target=http_server.serve_forever, daemon=True).start()
    Thread(target=https_server.serve_forever, daemon=True).start()

    inventory = base / "local.yml"

    def build_host_vars(vars_override=None):
        host_vars = {
            "xui_api_origin": f"http://127.0.0.1:{http_server.server_port}",
            "xui_api_base_path": "/private-path/",
            "xui_api_token": SECRET,
            "ansible_connection": "local",
            "ansible_python_interpreter": sys.executable,
        }
        if vars_override is not None:
            host_vars.update(vars_override)
        for k, v in list(host_vars.items()):
            if v is None:
                host_vars.pop(k)
        return host_vars

    def write_multi_inv(hosts_overrides):
        inventory.write_text(json.dumps({
            "xui": {"hosts": {name: build_host_vars(ov) for name, ov in hosts_overrides.items()}}
        }))

    def write_inv(vars_override=None):
        write_multi_inv({"one": vars_override})

    def run(ok=True, check=True, use_shims=False, play="config.yml", **opts):
        args = ["ansible-playbook", "-i", "local.yml", play, "--diff", "-vvv"]
        if play == "config.yml":
            args += ["-e", "xui_operation=subscription"]
        if check:
            args.append("--check")
        path_prefix = f"{shim_dir}:{base}" if use_shims else str(base)
        result = subprocess.run(
            args, cwd=base, capture_output=True, text=True, timeout=120,
            env={
                **os.environ,
                "PATH": path_prefix + ":" + os.environ["PATH"],
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_PIPELINING": "1",
                "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"),
                **opts,
            },
        )
        output = result.stdout + result.stderr
        assert SECRET not in output, f"Leaked SECRET in output:\n{output[-2000:]}"
        assert "private-path" not in output, f"Leaked base path in output:\n{output[-2000:]}"
        assert "未知步骤" not in output, f"Found 未知步骤 in output:\n{output[-2400:]}"
        assert (result.returncode == 0) == ok, output[-2400:]
        return output

    try:
        # 1. 缺失或未解密的 Vault 变量
        write_inv({"xui_api_origin": None, "xui_api_token": None})
        out = run(ok=False)
        assert "缺少面板 API 连接变量" in out and "ANSIBLE_VARS_ENABLED" in out

        write_inv({"xui_api_token": "$ANSIBLE_VAULT;1.1;AES256\n313233"})
        out = run(ok=False)
        assert "未解密的 Vault 密文" in out and "xui_api_token" in out

        # 2. 参数格式诊断
        for override, expected in [
            ({"xui_api_origin": "http://example.invalid"}, "xui_api_origin 格式无效"),
            ({"xui_api_base_path": "/../private-path/"}, "xui_api_base_path 格式无效"),
            ({"xui_api_token": ""}, "xui_api_token 格式无效"),
        ]:
            write_inv(override)
            assert expected in run(ok=False)

        # 3. 自签 HTTPS 与 xui_api_ca_path
        reset_state()
        write_inv({"xui_api_origin": f"https://127.0.0.1:{https_server.server_port}"})
        assert "TLS 证书校验失败" in run(ok=False)

        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{https_server.server_port}",
            "xui_api_ca_path": str(cert_file),
        })
        assert "订阅已开启，面板正在监听订阅端口" in run(ok=True)

        # 4. 连接失败
        write_inv({"xui_api_origin": f"http://127.0.0.1:{unused_port()}"})
        assert "连接失败" in run(ok=False)

        # 5. HTTP 状态码与非 JSON / HTML / success=false
        write_inv()
        for code_val, expected in [
            (302, "返回重定向（HTTP 302"),
            (401, "返回 HTTP 401（认证失败）"),
            (404, "返回 HTTP 404（接口不存在）"),
        ]:
            reset_state()
            state["status_code_for"] = {"server/status": code_val}
            assert expected in run(ok=False)

        reset_state()
        state["status_code_for"] = {"setting/all": 403}
        out = run(ok=False)
        assert "返回 HTTP 403（权限不足或被拒绝）" in out and "setting/all" in out

        reset_state()
        state["html"] = True
        assert "响应为 HTML 页面而非 JSON" in run(ok=False)

        reset_state()
        state["success"] = False
        assert "业务状态 success 不为 true" in run(ok=False)

        # 6. 面板版本与二进制版本一致校验
        reset_state()
        state["panel_version"] = "3.11.0"
        out = run(ok=False)
        assert "不支持当前面板版本" in out and "panelVersion=3.11.0" in out

        reset_state()
        state["panel_version"] = SECRET
        out = run(ok=False)
        assert "不支持当前面板版本" in out and "<非常规格式>" in out

        reset_state()
        state["include_panel_version"] = False
        assert "缺少 panelVersion 字段" in run(ok=False)

        reset_state()
        out = run(ok=False, MOCK_BIN_VER="3.4.2")
        assert "本机面板程序版本" in out and "不一致" in out

        # 7. /proc 权限不足诊断（exe / environ / fd）
        reset_state()
        out = run(ok=False, use_shims=True, MOCK_EXE_PERM="1")
        assert "节点权限不足，无法读取面板进程目录 /proc/<MainPID>/exe 或 cwd" in out and "-b" in out

        (proc20 / "environ").chmod(0)
        try:
            out = run(ok=False)
            assert "节点权限不足，无法读取面板进程环境变量 /proc/<MainPID>/environ" in out and "-b" in out
        finally:
            (proc20 / "environ").chmod(0o600)

        (proc20 / "fd").chmod(0)
        try:
            out = run(ok=False)
            assert "节点权限不足，无法读取进程套接字描述符 /proc/<PID>/fd" in out and "-b" in out
        finally:
            (proc20 / "fd").chmod(0o700)

        # 8. subEnable=false 与 subPort=0 / "" / None / 缺失兼容
        ports([(2053, 12)], proc20)
        for bad_or_empty_sub in (0, "", None, "__OMIT__"):
            reset_state()
            state["settings"] = dict(subEnable=False, webPort=2053)
            if bad_or_empty_sub != "__OMIT__":
                state["settings"]["subPort"] = bad_or_empty_sub
            out = run(ok=True)
            assert "订阅已关闭，订阅端口无监听（未配置独立订阅端口）" in out

        reset_state()
        state["settings"] = dict(subEnable=True, subPort=0, webPort=2053)
        assert "订阅已开启（subEnable=true），但 setting/all 中的 subPort 缺失或不是 1 至 65535 的整数" in run(ok=False)

        # 9. 空 XUI_PORT= 视为未覆盖；XUI_PORT 与 subPort 重叠报错
        reset_state()
        ports([(2053, 12), (2096, 13)], proc20)
        (proc20 / "environ").write_bytes(b"XUI_PORT=\0")
        assert "订阅已开启，面板正在监听订阅端口" in run(ok=True)

        (proc20 / "environ").write_bytes(b"XUI_PORT=abc\0")
        assert "面板进程环境变量 XUI_PORT 格式无效" in run(ok=False)

        (proc20 / "environ").write_bytes(b"XUI_PORT=2096\0")
        assert "与订阅端口（subPort）重叠" in run(ok=False)
        (proc20 / "environ").write_bytes(b"")

        reset_state()
        state["settings"] = dict(subEnable=True, subPort=2096, webPort=2096)
        assert "与订阅端口（subPort）重叠" in run(ok=False)

        # 10. 无 IPv6 /proc/<pid>/net/tcp6 兼容
        (proc20 / "net/tcp6").unlink()
        try:
            reset_state()
            ports([(2053, 12), (2096, 13)], proc20)
            assert "订阅已开启，面板正在监听订阅端口" in run(ok=True)

            reset_state()
            state["settings"] = dict(subEnable=False, subPort=0, webPort=2053)
            ports([(2053, 12)], proc20)
            assert "订阅已关闭，订阅端口无监听（未配置独立订阅端口）" in run(ok=True)
        finally:
            (proc20 / "net/tcp6").write_text("header inode\n")

        # 11. 监听冲突、未监听、额外端口、设置漂移、MainPID 漂移
        reset_state()
        ports([(2053, 12), (2096, 999)], proc20)
        assert "订阅端口存在其他进程监听冲突" in run(ok=False)

        reset_state()
        ports([(2053, 12)], proc20)
        assert "面板配置显示订阅已开启（subEnable=true），但面板进程未监听订阅端口" in run(ok=False)

        reset_state()
        ports([(2053, 12), (2096, 13), (8888, 14)], proc20)
        assert "面板进程监听端口集合与配置不符" in run(ok=False)

        reset_state()
        ports([(2053, 12), (2096, 13)], proc20)
        state["flip_on_second_setting"] = True
        assert "两次采样期间订阅开关或端口设置发生漂移" in run(ok=False)

        reset_state()
        pid_file = base / "pid_seq"
        pid_file.write_text("20\n21\n")
        assert "两次采样期间面板主进程（MainPID）发生变化" in run(ok=False, MOCK_PID_FILE=str(pid_file))

        # 12. 多节点失败/不可达互不串扰（回归：修复 any_errors_fatal 误中断导致的“未知步骤”）
        reset_state()
        ports([(2053, 12), (2096, 13)], proc20)
        write_multi_inv({"bad": {"xui_api_token": None}, "hk01": {}})
        out = run(ok=False)
        assert "缺少面板 API 连接变量" in out and "校验面板 API 连接参数" in out
        assert "订阅已开启，面板正在监听订阅端口" in out

        reset_state()
        write_multi_inv({
            "offline": {
                "ansible_connection": "ssh",
                "ansible_host": "127.0.0.1",
                "ansible_port": unused_port(),
                "ansible_user": "deploy",
                "ansible_ssh_extra_args": "-o ConnectTimeout=2 -o StrictHostKeyChecking=no -o ControlMaster=no -o BatchMode=yes",
            },
            "hk01": {},
        })
        out = run(ok=False, ANSIBLE_SSH_RETRIES="0")
        assert "UNREACHABLE!" in out
        assert "订阅已开启，面板正在监听订阅端口" in out

        reset_state()
        write_multi_inv({
            "bad_missing": {"xui_api_token": None},
            "bad_conn": {"xui_api_origin": f"http://127.0.0.1:{unused_port()}"},
            "hk01": {},
        })
        out = run(ok=False)
        assert "缺少面板 API 连接变量" in out
        assert "连接失败" in out and "请求面板接口 server/status" in out
        assert "订阅已开启，面板正在监听订阅端口" in out

        # 13. no_log 内 become 失败与未定义变量模板失败诊断
        reset_state()
        write_inv({"ansible_become": True, "ansible_become_exe": "/nonexistent_sudo_bin"})
        out = run(ok=False)
        assert "请求面板接口 server/status" in out
        assert "远端提权或权限失败" in out and "-b -K" in out

        reset_state()
        write_inv({"xui_api_origin": "https://{{ 1 / 0 }}"})
        out = run(ok=False)
        assert "校验面板 API 连接参数" in out and "变量未定义或模板解析失败" in out

        reset_state()
        write_inv({"ansible_python_interpreter": "/usr/bin/{{ _never_defined_var }}"})
        out = run(ok=False)
        assert "请求面板接口 server/status" in out and "变量未定义或模板解析失败" in out

        # 14. 外部剧本启用 any_errors_fatal: true 时，被连带中断节点也不得落入“未知步骤”
        reset_state()
        (base / "fatal_sub.yml").write_text(json.dumps([{
            "hosts": "xui",
            "gather_facts": False,
            "any_errors_fatal": True,
            "roles": ["xui_subscription"],
        }]))
        write_multi_inv({"bad": {"xui_api_token": None}, "sibling": {}})
        out = run(ok=False, play="fatal_sub.yml")
        assert "校验面板 API 连接参数" in out
        assert "当前节点未记录具体任务失败信息（可能被同批其他节点触发中断，请确认剧本未启用 any_errors_fatal）" in out

        # 15. MainPID=0、缺少 /proc/<PID>/net/tcp 阶段诊断与布尔类型端口拦截
        reset_state()
        write_inv()
        out = run(ok=False, MOCK_MAIN_PID="0")
        assert "核对面板主进程（MainPID）" in out and "未运行或无有效主进程" in out

        tcp_path = proc20 / "net/tcp"
        tcp_bak = proc20 / "net/tcp.bak"
        tcp_path.rename(tcp_bak)
        try:
            reset_state()
            out = run(ok=False)
            assert "读取面板 TCP 监听表（/proc/net/tcp）" in out and "无法读取 IPv4 TCP 监听表" in out
        finally:
            tcp_bak.rename(tcp_path)

        reset_state()
        state["settings"] = dict(subEnable=True, subPort=2096, webPort=True)
        assert "webPort 缺失或不是 1 至 65535 的整数" in run(ok=False)

        print("PASS subscription_smoke")
    finally:
        http_server.shutdown()
        https_server.shutdown()
