"""Exercise API-only xui_subscription (subEnable) and xui_api redacted staged diagnostics."""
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
    forbidden_proc = base / "forbidden-proc"
    forbidden_proc.mkdir()
    forbidden_proc.chmod(0o000)

    shutil.copy(ROOT / "config.yml", base)
    shutil.copytree(ROOT / "roles", base / "roles")

    api_vars = base / "roles/xui_api/vars/main.yml"
    code = api_vars.read_text()
    for old, new in [
        ("/usr/local/x-ui", base / "must-not-touch-home"),
        ("/proc", forbidden_proc),
    ]:
        code = code.replace(old, str(new))
    api_vars.write_text(code)

    forbidden_flag = base / "forbidden_cmd_called"
    for tool_name in ("systemctl", "grep"):
        script(base / tool_name, f"""
import pathlib, sys
pathlib.Path({str(forbidden_flag)!r}).write_text(sys.argv[0])
sys.exit(99)
""")

    state = {
        "events": [],
        "status_code_for": {},
        "panel_version": "3.12.0",
        "include_panel_version": True,
        "core_state": "running",
        "settings": dict(subEnable=True, subPort=2096, webPort=2053),
        "raw_obj_for": {},
        "html": False,
        "success": True,
    }

    def reset_state():
        state["events"].clear()
        state["status_code_for"] = {}
        state["panel_version"] = "3.12.0"
        state["include_panel_version"] = True
        state["core_state"] = "running"
        state["settings"] = dict(subEnable=True, subPort=2096, webPort=2053)
        state["raw_obj_for"] = {}
        state["html"] = False
        state["success"] = True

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
            if endpoint in state["raw_obj_for"]:
                obj = state["raw_obj_for"][endpoint]
            elif endpoint == "server/status":
                assert self.command == "GET"
                assert "Content-Type" not in self.headers
                obj = dict(xray=dict(version="26.11.9", state=state["core_state"]))
                if state["include_panel_version"]:
                    obj["panelVersion"] = state["panel_version"]
            elif endpoint == "setting/all":
                assert self.command == "POST"
                override = getattr(self.server, "settings_override", None)
                obj = dict(override if override is not None else state["settings"])
            else:
                self.send_error(404, "not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(dict(success=state["success"], obj=obj, msg=SECRET)).encode())

        do_POST = do_GET

    def start_tls_server(cert_path, key_path):
        srv = HTTPServer(("127.0.0.1", 0), Panel)
        tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        srv.socket = tls_ctx.wrap_socket(srv.socket, server_side=True)
        Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def make_ca_signed(prefix, cn, san, startdate=None, enddate=None, days="5"):
        key_path = base / f"{prefix}.key"
        csr_path = base / f"{prefix}.csr"
        crt_path = base / f"{prefix}.pem"
        ext_path = base / f"{prefix}.ext"
        ext_path.write_text(f"basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nsubjectAltName={san}\n")
        subprocess.run([
            "openssl", "req", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key_path), "-out", str(csr_path), "-subj", f"/CN={cn}",
        ], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if startdate and enddate:
            ca_dir = base / f"cadb_{prefix}"
            ca_dir.mkdir()
            (ca_dir / "index.txt").write_text("")
            (ca_dir / "serial").write_text("1000\n")
            ca_cnf = ca_dir / "ca.cnf"
            ca_cnf.write_text(f"""[ca]
default_ca = CA_default
[CA_default]
dir = {ca_dir}
database = $dir/index.txt
new_certs_dir = $dir
certificate = {ca_cert}
private_key = {ca_key}
serial = $dir/serial
default_md = sha256
policy = policy_any
copy_extensions = none
[policy_any]
commonName = supplied
""")
            subprocess.run([
                "openssl", "ca", "-batch", "-config", str(ca_cnf),
                "-startdate", startdate, "-enddate", enddate,
                "-extfile", str(ext_path), "-in", str(csr_path), "-out", str(crt_path),
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        else:
            subprocess.run([
                "openssl", "x509", "-req", "-in", str(csr_path),
                "-CA", str(ca_cert), "-CAkey", str(ca_key), "-CAcreateserial",
                "-out", str(crt_path), "-days", days, "-extfile", str(ext_path),
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return crt_path, key_path

    cert_file = base / "cert.pem"
    key_file = base / "key.pem"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key_file), "-out", str(cert_file), "-days", "1",
        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
    ], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    ca_cert = base / "ca.pem"
    ca_key = base / "ca.key"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(ca_key), "-out", str(ca_cert), "-days", "30",
        "-subj", "/CN=Test Root CA",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
    ], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    leaf_crt, leaf_key = make_ca_signed("leaf", "127.0.0.1", "IP:127.0.0.1")
    chain_crt = base / "leaf-chain.pem"
    chain_crt.write_text(leaf_crt.read_text() + "\n" + ca_cert.read_text())
    mismatch_ip_crt, mismatch_ip_key = make_ca_signed("mis_ip", "127.0.0.2", "IP:127.0.0.2")
    mismatch_dns_crt, mismatch_dns_key = make_ca_signed("mis_dns", "wrong-host.invalid", "DNS:wrong-host.invalid")
    expired_crt, expired_key = make_ca_signed(
        "expired", "127.0.0.1", "IP:127.0.0.1",
        startdate="20200101000000Z", enddate="20200102000000Z",
    )
    future_crt, future_key = make_ca_signed(
        "future", "127.0.0.1", "IP:127.0.0.1",
        startdate="20350101000000Z", enddate="20350105000000Z",
    )
    bad_pem = base / "bad-ca.pem"
    bad_pem.write_text("not a pem file\n")

    http_server = HTTPServer(("127.0.0.1", 0), Panel)
    Thread(target=http_server.serve_forever, daemon=True).start()
    http_server_closed = HTTPServer(("127.0.0.1", 0), Panel)
    http_server_closed.settings_override = dict(subEnable=False, subPort=2096, webPort=2053)
    Thread(target=http_server_closed.serve_forever, daemon=True).start()

    https_server = start_tls_server(cert_file, key_file)
    ca_leaf_server = start_tls_server(leaf_crt, leaf_key)
    ca_chain_server = start_tls_server(chain_crt, leaf_key)
    mismatch_ip_server = start_tls_server(mismatch_ip_crt, mismatch_ip_key)
    mismatch_dns_server = start_tls_server(mismatch_dns_crt, mismatch_dns_key)
    expired_server = start_tls_server(expired_crt, expired_key)
    future_server = start_tls_server(future_crt, future_key)
    tls_servers = [
        https_server,
        ca_leaf_server,
        ca_chain_server,
        mismatch_ip_server,
        mismatch_dns_server,
        expired_server,
        future_server,
    ]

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

    def run(ok=True, check=False, play="config.yml", **opts):
        args = ["ansible-playbook", "-i", "local.yml", play, "--diff", "-vvv"]
        if play == "config.yml":
            args += ["-e", "xui_operation=subscription"]
        if check:
            args.append("--check")
        result = subprocess.run(
            args, cwd=base, capture_output=True, text=True, timeout=120,
            env={
                **os.environ,
                "PATH": str(base) + ":" + os.environ["PATH"],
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
        assert not forbidden_flag.exists(), f"Forbidden command invoked: {forbidden_flag.read_text()}"
        assert (result.returncode == 0) == ok, output[-2400:]
        return output

    try:
        # 1. 开启（subEnable=true）：Ansible 原生红色 FAILED!、--check 与正式执行一致、只调用一次 setting/all、兼容异常或缺失的端口字段
        write_inv()
        for check_mode in (False, True):
            reset_state()
            out = run(ok=False, check=check_mode)
            assert "TASK [xui_subscription : 显示订阅检测结果]" in out
            assert "fatal: [one]: FAILED!" in out
            assert "订阅服务已开启（订阅端口：2096）" in out
            assert "订阅服务已关闭" not in out
            assert "无法判断订阅状态" not in out
            assert state["events"] == ["server/status", "setting/all"]

        for sub_port in ("__OMIT__", 0, "", None, True, "bad", 70000, SECRET):
            reset_state()
            state["settings"] = dict(subEnable=True, webPort=2096)
            if sub_port != "__OMIT__":
                state["settings"]["subPort"] = sub_port
            out = run(ok=False)
            assert "fatal: [one]: FAILED!" in out
            assert "订阅服务已开启" in out and "订阅端口：" not in out
            assert "无法判断订阅状态" not in out

        reset_state()
        state["settings"] = dict(subEnable=True, subPort=2096)
        out = run(ok=False)
        assert "fatal: [one]: FAILED!" in out
        assert "订阅服务已开启（订阅端口：2096）" in out
        assert "无法判断订阅状态" not in out

        reset_state()
        state["settings"] = dict(subEnable=True, subPort=2096, webPort=2096)
        out = run(ok=False)
        assert "fatal: [one]: FAILED!" in out
        assert "订阅服务已开启（订阅端口：2096）" in out
        assert "无法判断订阅状态" not in out

        for ver, cstate in (("3.4.2", "stop"), ("3.12.0", "running")):
            reset_state()
            state["panel_version"] = ver
            state["core_state"] = cstate
            out = run(ok=False)
            assert "fatal: [one]: FAILED!" in out
            assert "订阅服务已开启（订阅端口：2096）" in out
            assert "无法判断订阅状态" not in out

        # 2. 关闭（subEnable=false）：绿色 ok 输出，纯关闭批量返回 0，与开启节点同批互不阻断
        for check_mode in (False, True):
            reset_state()
            state["settings"] = dict(subEnable=False, subPort=2096, webPort=2053)
            out = run(ok=True, check=check_mode)
            assert "ok: [one]" in out
            assert "订阅服务已关闭（订阅端口：2096）" in out
            assert "订阅服务已开启" not in out
            assert "FAILED!" not in out
            assert state["events"] == ["server/status", "setting/all"]

        for sub_port in ("__OMIT__", 0, "", None, SECRET):
            reset_state()
            state["settings"] = dict(subEnable=False, webPort=2053)
            if sub_port != "__OMIT__":
                state["settings"]["subPort"] = sub_port
            out = run(ok=True)
            assert "ok: [one]" in out
            assert "订阅服务已关闭" in out and "订阅端口：" not in out
            assert "FAILED!" not in out

        reset_state()
        write_multi_inv({
            "off01": {"xui_api_origin": f"http://127.0.0.1:{http_server_closed.server_port}"},
            "off02": {"xui_api_origin": f"http://127.0.0.1:{http_server_closed.server_port}"},
        })
        out = run(ok=True)
        assert "ok: [off01]" in out and "ok: [off02]" in out
        assert "订阅服务已关闭（订阅端口：2096）" in out
        assert "订阅服务已开启" not in out
        assert "FAILED!" not in out

        reset_state()
        write_multi_inv({
            "sub_on": {},
            "sub_off": {"xui_api_origin": f"http://127.0.0.1:{http_server_closed.server_port}"},
        })
        out = run(ok=False, ANSIBLE_NOCOLOR="0", ANSIBLE_FORCE_COLOR="1")
        assert "\x1b[0;31mfatal: [sub_on]: FAILED!" in out
        assert "订阅服务已开启（订阅端口：2096）" in out
        assert "\x1b[0;32mok: [sub_off]" in out
        assert "订阅服务已关闭（订阅端口：2096）" in out
        assert "无法判断订阅状态" not in out
        write_inv()

        # 3. subEnable 缺失、非布尔或 obj 非对象时脱敏报错
        for bad_enable in ("__OMIT__", "true", 1, 0, None, SECRET):
            reset_state()
            state["settings"] = dict(subPort=2096, webPort=2053)
            if bad_enable != "__OMIT__":
                state["settings"]["subEnable"] = bad_enable
            out = run(ok=False)
            assert "校验面板订阅开关（setting/all）" in out
            assert "setting/all 缺少布尔型 subEnable 字段" in out

        reset_state()
        state["raw_obj_for"] = {"setting/all": ["bad"]}
        out = run(ok=False)
        assert "校验面板订阅开关（setting/all）" in out
        assert "setting/all 返回的 obj 不是对象" in out

        # 4. 缺失、未解密的 Vault 变量及参数格式诊断
        write_inv({"xui_api_origin": None, "xui_api_token": None})
        out = run(ok=False)
        assert "缺少面板 API 连接变量" in out and "ANSIBLE_VARS_ENABLED" in out

        write_inv({"xui_api_token": "$ANSIBLE_VAULT;1.1;AES256\n313233"})
        out = run(ok=False)
        assert "未解密的 Vault 密文" in out and "xui_api_token" in out

        for override, expected in [
            ({"xui_api_origin": "http://example.invalid"}, "xui_api_origin 格式无效"),
            ({"xui_api_base_path": "/../private-path/"}, "xui_api_base_path 格式无效"),
            ({"xui_api_token": ""}, "xui_api_token 格式无效"),
            ({"xui_api_timeout": True}, "xui_api_timeout 无效"),
        ]:
            write_inv(override)
            assert expected in run(ok=False)

        # 5. TLS 证书校验细化诊断与 xui_api_ca_path（保持 validate_certs: true 不变）
        reset_state()
        write_inv({"xui_api_origin": f"https://127.0.0.1:{https_server.server_port}"})
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "证书为自签且未受信任" in out

        state["settings"]["subEnable"] = False
        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{https_server.server_port}",
            "xui_api_ca_path": str(cert_file),
        })
        out = run(ok=True)
        assert "ok: [one]" in out and "订阅服务已关闭（订阅端口：2096）" in out

        write_inv({"xui_api_origin": f"https://127.0.0.1:{ca_leaf_server.server_port}"})
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "无法验证证书签发链" in out

        write_inv({"xui_api_origin": f"https://127.0.0.1:{ca_chain_server.server_port}"})
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "证书链包含未受信任的自签根/私有 CA" in out

        state["settings"]["subEnable"] = False
        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{ca_leaf_server.server_port}",
            "xui_api_ca_path": str(ca_cert),
        })
        out = run(ok=True)
        assert "ok: [one]" in out and "订阅服务已关闭（订阅端口：2096）" in out
        reset_state()

        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{mismatch_ip_server.server_port}",
            "xui_api_ca_path": str(ca_cert),
        })
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "证书主机名或 IP 与访问地址不匹配" in out
        assert "127.0.0.2" not in out

        write_inv({
            "xui_api_origin": f"https://localhost:{mismatch_dns_server.server_port}",
            "xui_api_ca_path": str(ca_cert),
        })
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "证书主机名或 IP 与访问地址不匹配" in out
        assert "wrong-host.invalid" not in out

        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{expired_server.server_port}",
            "xui_api_ca_path": str(ca_cert),
        })
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "证书已过期" in out

        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{future_server.server_port}",
            "xui_api_ca_path": str(ca_cert),
        })
        out = run(ok=False)
        assert "TLS 证书校验失败" in out and "证书尚未生效" in out

        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{ca_leaf_server.server_port}",
            "xui_api_ca_path": str(base / "missing-ca.pem"),
        })
        out = run(ok=False)
        assert "读取本地文件失败" in out and "xui_api_ca_path" in out

        write_inv({
            "xui_api_origin": f"https://127.0.0.1:{ca_leaf_server.server_port}",
            "xui_api_ca_path": str(bad_pem),
        })
        out = run(ok=False)
        assert "加载 xui_api_ca_path 失败" in out and "PEM" in out

        # 6. 连接失败、HTTP 状态码与非 JSON / HTML / success=false
        write_inv({"xui_api_origin": f"http://127.0.0.1:{unused_port()}"})
        assert "连接失败" in run(ok=False)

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

        # 7. 面板版本校验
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

        # 8. 多节点失败/不可达隔离与 rescue 兜底诊断
        reset_state()
        write_multi_inv({"bad": {"xui_api_token": None}, "hk01": {}})
        out = run(ok=False)
        assert "缺少面板 API 连接变量" in out and "校验面板 API 连接参数" in out
        assert "fatal: [hk01]: FAILED!" in out
        assert "TASK [xui_subscription : 显示订阅检测结果]" in out
        assert "订阅服务已开启（订阅端口：2096）" in out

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
        assert "fatal: [hk01]: FAILED!" in out
        assert "订阅服务已开启（订阅端口：2096）" in out

        reset_state()
        write_multi_inv({
            "bad_missing": {"xui_api_token": None},
            "bad_conn": {"xui_api_origin": f"http://127.0.0.1:{unused_port()}"},
            "hk01": {},
            "hk02": {"xui_api_origin": f"http://127.0.0.1:{http_server_closed.server_port}"},
        })
        out = run(ok=False)
        assert "缺少面板 API 连接变量" in out
        assert "连接失败" in out and "请求面板接口 server/status" in out
        assert "fatal: [hk01]: FAILED!" in out
        assert "订阅服务已开启（订阅端口：2096）" in out
        assert "ok: [hk02]" in out
        assert "订阅服务已关闭（订阅端口：2096）" in out

        reset_state()
        write_inv({"ansible_become": True, "ansible_become_exe": "/nonexistent_sudo_bin"})
        out = run(ok=False)
        assert "请求面板接口 server/status" in out
        assert "远端提权或权限失败" in out and "无需提权" in out

        reset_state()
        write_inv({"xui_api_origin": "https://{{ 1 / 0 }}"})
        out = run(ok=False)
        assert "校验面板 API 连接参数" in out and "变量未定义或模板解析失败" in out

        reset_state()
        write_inv({"ansible_python_interpreter": "/usr/bin/{{ _never_defined_var }}"})
        out = run(ok=False)
        assert "请求面板接口 server/status" in out and "变量未定义或模板解析失败" in out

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

        print("PASS subscription_smoke")
    finally:
        forbidden_proc.chmod(0o700)
        http_server.shutdown()
        http_server_closed.shutdown()
        for srv in tls_servers:
            srv.shutdown()
