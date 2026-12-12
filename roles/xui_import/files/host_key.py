"""控制端 OpenSSH 主机身份检查。标准输出仅包含预定义的诊断。"""
import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile


class Problem(Exception):
    pass


def run(argv):
    # 代理也受总时限约束，且不继承终端或可用的密码提示程序。
    env = {**os.environ, "LC_ALL": "C", "SSH_ASKPASS_REQUIRE": "never"}
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env, start_new_session=True) as proc:
        try:
            return proc.communicate(timeout=12)[0].decode(errors="replace"), proc.returncode
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise Problem("SSH 握手超时，请检查端口、代理和跳板配置。")


def config(ssh, host):
    output, rc = run([*ssh, "-G", "--", host])
    if rc:
        raise Problem("无法解析 SSH 连接配置，请检查端口及代理参数。")
    return dict(line.split(" ", 1) for line in output.splitlines() if " " in line)


def verify_jumps(ssh, cfg, visited=()):
    chain = cfg.get("proxyjump", "none")
    if chain == "none":
        return
    for jump in chain.split(","):
        if jump in visited or len(visited) >= 12:
            raise Problem("跳板链存在循环或层数过多。")
        endpoint = urlsplit(jump if jump.startswith("ssh://") else "ssh://" + jump)
        if not endpoint.hostname or endpoint.password or endpoint.path:
            raise Problem("无法解析跳板目标。")
        args = [ssh[0]]
        # OpenSSH 将显式 -F 配置转交给隐式跳板客户端。
        for index, arg in enumerate(ssh[1:], 1):
            if arg == "-F":
                args.extend(["-F", ssh[index + 1]])
            elif arg.startswith("-F"):
                args.append(arg)
        if endpoint.port:
            args.extend(["-p", str(endpoint.port)])
        if endpoint.username:
            args.extend(["-l", endpoint.username])
        jump_cfg = config(args, endpoint.hostname)
        if (jump_cfg.get("stricthostkeychecking") not in ("true", "yes")
                or jump_cfg.get("batchmode") not in ("true", "yes")
                or jump_cfg.get("updatehostkeys") not in ("false", "no")
                or jump_cfg.get("controlpath", "none") != "none"
                or jump_cfg.get("nohostauthenticationforlocalhost") in ("true", "yes")):
            raise Problem("请在跳板的 SSH Host 配置中设置 StrictHostKeyChecking yes、BatchMode yes、UpdateHostKeys no、ControlPath none，并启用本地主机校验。")
        verify_jumps(args, jump_cfg, (*visited, jump))


def handshake(ssh, host, tmp, extra=()):
    log = tmp / "ssh.log"
    log.unlink(missing_ok=True)
    run([ssh[0], "-vv", "-E", str(log), *extra, *ssh[1:], "-NT", "--", host])
    details = log.read_text(errors="replace")
    key = re.search(r"^debug1: Server host (?:key|certificate): (\S+) (SHA256:[A-Za-z0-9+/]+)(?:,.*)?$", details, re.M)
    if key and "debug1: SSH2_MSG_SERVICE_ACCEPT received" in details:
        return "match", key[2]
    if any(s in details for s in ("REMOTE HOST IDENTIFICATION HAS CHANGED", "REVOKED HOST KEY", "revoked by file")):
        raise Problem("主机密钥冲突或已撤销。请在服务商控制台核实换钥记录，保留已有信任。")
    if key and "and you have requested strict checking" in details:
        return "missing", key[2]
    raise Problem("SSH 握手未能验证主机身份，请检查网络、代理、跳板信任或 SSH 算法配置。")


def fingerprint(blob):
    return "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(blob, validate=True)).digest()).decode().rstrip("=")


def pin_value(pin):
    if not pin or re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", pin):
        return pin
    parts = pin.split()
    if len(parts) >= 2 and parts[0] in ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521"):
        return fingerprint(parts[1])
    raise Problem("请提供已独立核验的 SHA256 指纹或 OpenSSH 主机公钥。")


def paths(cfg, name):
    result = []
    for entry in shlex.split(cfg.get(name, "")):
        if entry == "none":
            continue
        path = Path(entry).expanduser()
        if not path.is_absolute() or any(c in entry for c in ("%", "$")):
            raise Problem("登记需要可解析的绝对 known_hosts 路径，请检查 SSH 配置。")
        result.append(path)
    return result


def ensure_absent(files, name):
    for path in files:
        if path == Path(os.devnull):
            continue
        if path.exists():
            _, rc = run(["ssh-keygen", "-F", name, "-f", str(path)])
            if rc == 0:
                raise Problem("已有该目标的信任记录，本次握手未匹配。请核对冲突，原记录已保留。")
            if rc != 1 or not path.is_file() or not os.access(path, os.R_OK):
                raise Problem("无法检查已有 known_hosts 记录。")


def register(ssh, host, cfg, tmp, pin, check):
    user_files = paths(cfg, "userknownhostsfile")
    files = [*user_files, *paths(cfg, "globalknownhostsfile")]
    if not user_files or cfg.get("knownhostscommand", "none") != "none":
        raise Problem("当前 SSH 信任由外部管理，请通过其管理入口登记公钥。")
    # 让 OpenSSH 提供实际查询名称（包括 HostKeyAlias、端口）和协商的公钥。
    candidate = tmp / "candidate"
    callback = shlex.join([sys.executable, str(Path(__file__).resolve()), "capture",
                           str(candidate), "%I", "%H", "%t", "%K"])
    state, seen = handshake(ssh, host, tmp, ["-o", "KnownHostsCommand=" + callback])
    if seen != pin or state != "missing" or not candidate.exists():
        raise Problem("实际主机密钥与独立指纹不符，或信任状态已改变，请重新核对。")
    name, kind, blob = candidate.read_text().split()
    if not re.fullmatch(r"[a-zA-Z0-9_.:\[\]-]+", name) or fingerprint(blob) != pin:
        raise Problem("目标名称或公钥核验失败。")
    ensure_absent(files, name)
    state, seen = handshake(ssh, host, tmp, ["-o", f'UserKnownHostsFile="{candidate}"'])
    if state != "match" or seen != pin:
        raise Problem("目标未通过独立公钥的严格握手验证。")
    if check:
        print("预演通过，预计登记已核验的主机密钥。")
        return 3
    target = user_files[0]
    if not target.parent.exists() and target.parent == Path.home() / ".ssh":
        target.parent.mkdir(mode=0o700, exist_ok=True)
    parent = target.parent.stat()
    if (target.resolve() != target or parent.st_uid != os.getuid() or parent.st_mode & 0o022):
        raise Problem("请检查用户 known_hosts 路径、目录所有者和写权限。")
    fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "rb+") as out:
        fcntl.flock(out, fcntl.LOCK_EX)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022 or info.st_nlink != 1:
            raise Problem("请检查用户 known_hosts 的类型、所有者和权限。")
        # 并发登记可能已经成功，锁内重新核验；绝不替换其它条目。
        state, seen = handshake(ssh, host, tmp)
        if seen != pin:
            raise Problem("主机密钥已变化，请重新核对。")
        if state == "match":
            print("已匹配可信主机密钥。")
            return 0
        ensure_absent(files, name)
        salt = os.urandom(20)
        digest = hmac.digest(salt, name.encode(), "sha1")
        hashed = "|1|" + base64.b64encode(salt).decode() + "|" + base64.b64encode(digest).decode()
        prefix = b""
        if info.st_size:
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                prefix = b"\n"
        os.write(fd, prefix + f"{hashed} {kind} {blob}\n".encode())
        os.fsync(fd)
    state, seen = handshake(ssh, host, tmp)
    if state != "match" or seen != pin:
        raise Problem("已追加核验的公钥，但活动配置复核失败，请检查 known_hosts 路径。")
    print("已登记主机密钥，并通过活动 SSH 配置复核。")
    return 3


def main(data):
    opts = data["options"]
    host = opts["host"] or data["host"]
    if not re.fullmatch(r"[A-Za-z0-9_:.][A-Za-z0-9_.:%-]*", host):
        raise Problem("SSH 目标格式无效。")
    ssh = [opts["ssh_executable"] or "ssh", *shlex.split(opts["ssh_args"])]
    for option, value in [("Port", opts["port"]), ("User", opts["remote_user"])]:
        if value:
            ssh.extend(["-o", f"{option}={value}"])
    for option in ("ssh_common_args", "ssh_extra_args"):
        ssh.extend(shlex.split(opts[option] or ""))
    cfg = config(ssh, host)
    if (not opts["host_key_checking"] or cfg.get("stricthostkeychecking") not in ("true", "yes")
            or cfg.get("controlpath", "none") != "none" or cfg.get("updatehostkeys") not in ("false", "no")):
        raise Problem("请启用严格主机密钥检查，关闭连接复用及自动更新主机密钥。")
    verify_jumps(ssh, cfg)
    # 保留实际连接路径，禁用登录、转发和本地命令；不访问远端文件。
    limits = ["BatchMode=yes", "PreferredAuthentications=none", "IdentityAgent=none",
              "IdentityFile=none", "FingerprintHash=sha256", "ClearAllForwardings=yes",
              "PermitLocalCommand=no", "ConnectTimeout=6", "ConnectionAttempts=1",
              "NoHostAuthenticationForLocalhost=no", "VerifyHostKeyDNS=no"]
    ssh[1:1] = [arg for limit in limits for arg in ("-o", limit)]
    pin = pin_value(data["pin"])
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        state, seen = handshake(ssh, host, tmp)
        if pin and seen != pin:
            raise Problem("实际主机密钥与独立指纹不符。请核对目标及协商的主机密钥算法。")
        if state == "match":
            print("已匹配可信主机密钥。")
            return 0
        if not pin:
            raise Problem("缺少目标的可信主机密钥。请在服务商控制台核对指纹，再按 README 使用 --tags ssh_host_key 和 xui_import_host_key 登记。")
        return register(ssh, host, cfg, tmp, pin, data["check"])


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["capture"]:
            path, reason, name, kind, blob = sys.argv[2:]
            if reason == "HOSTNAME":
                Path(path).write_text(f"{name} {kind} {blob}\n")
        else:
            sys.exit(main(json.load(sys.stdin)))
    except Problem as exc:
        print(str(exc))
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError):
        print("控制端 SSH 检查失败，请检查 OpenSSH、连接配置及 known_hosts 文件权限。")
        sys.exit(1)
