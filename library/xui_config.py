#!/usr/bin/python
"""Node-local 3x-ui configuration operations for stock Linux installations."""
from contextlib import closing
from copy import deepcopy
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import time
import uuid

from ansible.module_utils.basic import AnsibleModule

HOME = Path("/usr/local/x-ui")
DB = Path("/etc/x-ui/x-ui.db")
STORE = Path("/var/lib/xui-private")
PROC = Path("/proc")
KEY = "xrayTemplateConfig"
GUARD = {"action": "block", "ip": ["::/0"]}


class Problem(Exception):
    """Only fixed, non-sensitive messages may reach the controller."""


def require(ok, message):
    if not ok:
        raise Problem(message)


def command(args, data=None):
    # 不把配置放进 argv；即使校验失败也不回传可能含凭据的诊断。
    result = subprocess.run(args, input=data, cwd=HOME, capture_output=True, timeout=45)
    require(result.returncode == 0, "systemctl、版本查询或 Xray 校验失败")
    return result.stdout.strip()


def descriptors(proc):
    # 遍历中短连接可能消失，权限错误仍必须向上传播。
    for fd in (proc / "fd").iterdir():
        try:
            yield os.readlink(fd)
        except FileNotFoundError:
            continue


def panel(unit):
    pid = command(["systemctl", "show", "-p", "MainPID", "--value", unit])
    require(pid.isdigit() and int(pid) > 1 and
            command(["systemctl", "is-active", unit]) == b"active", "面板未运行")
    proc = PROC / pid.decode()
    require((proc / "exe").samefile(HOME / "x-ui") and (proc / "cwd").samefile(HOME),
            "非标准面板安装路径")
    require(command([HOME / "x-ui", "-v"]) == b"3.12.0", "仅支持 3x-ui 3.12.0")
    env = dict(entry.split(b"=", 1) for entry in (proc / "environ").read_bytes().split(b"\0") if entry)
    require(env.get(b"XUI_DB_TYPE", b"sqlite") in (b"", b"sqlite") and
            str(DB) in descriptors(proc),
            "未确认面板使用标准 SQLite 库")
    return proc, env


def core(proc):
    # Go 可能从任意线程派生子进程，核对实际 exe、工作目录和 -c 参数。
    children = set()
    for file in proc.glob("task/*/children"):
        children.update(file.read_text().split())
    found = []
    for pid in children:
        child = PROC / pid
        binary = (child / "exe").resolve(strict=True)
        if binary.parent == HOME / "bin" and binary.name.startswith("xray-linux-"):
            args = (child / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            if len(args) == 3 and args[1] == b"-c" and (child / "cwd").samefile(HOME):
                if (HOME / os.fsdecode(args[2])).resolve() == HOME / "bin/config.json":
                    found.append((child, binary))
    require(len(found) == 1, "未确认唯一使用 bin/config.json 的 Xray 子进程")
    return found[0]


def setting(db, key):
    rows = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchall()
    require(len(rows) <= 1 and (not rows or isinstance(rows[0][0], str)), "设置重复或为空值")
    return rows[0][0] if rows else None


def read_settings(*keys):
    # mode=ro 防止误建库；同一快照读取，保留 WAL 中已提交的数据。
    with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return [setting(db, key) for key in keys]


def listeners(proc):
    # 只认 MainPID 持有的 LISTEN 套接字，另保留同一网络命名空间的端口冲突证据。
    sockets = set(descriptors(proc))
    ports = []
    for name in ("tcp", "tcp6"):
        lines = (proc / "net" / name).read_text().splitlines()
        require("inode" in lines[0], "无法核对监听表")
        for row in lines[1:]:
            fields = row.split()
            if fields[3] == "0A":
                ports.append((int(fields[1].split(":")[1], 16), "socket:[" + fields[9] + "]" in sockets))
    return ports


def subscription(unit):
    proc, env = panel(unit)
    keys = ("subEnable", "subPort", "webPort")
    values = read_settings(*keys)
    switch, sub, web = values
    # 上游缺省 subEnable=true；没有显式开关时保守报告未知。
    require(switch in ("true", "false", "True", "False", "TRUE", "FALSE",
                       "t", "f", "T", "F", "1", "0"), "subEnable 缺失或非法（缺省开启）")
    enabled = switch.lower() in ("true", "t", "1")
    web = env.get(b"XUI_PORT", b"").decode() or web or "2053"
    sub = sub or "2096"
    require(all(re.fullmatch("[0-9]+", p) and 0 < int(p) <= 65535 for p in (sub, web))
            and int(web) != int(sub), "订阅或面板端口非法、重叠")
    for _ in range(2):
        ports = listeners(proc)
        owned = sorted(p for p, own in ports if own)
        expected = sorted([int(web), int(sub)] if enabled else [int(web)])
        require(owned == expected and sum(p == int(sub) for p, _ in ports) == int(enabled),
                "subEnable=" + str(enabled).lower() + "，实际监听与配置不符或有冲突")
        time.sleep(0.3)
    require(panel(unit)[0] == proc and read_settings(*keys) == values, "检测期间进程或配置变化")
    if enabled:
        return "已开启，subEnable=true，面板进程监听 Web 和订阅端口"
    return "已关闭，subEnable=false，面板进程只监听 Web，订阅端口无监听"


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 包含重复字段")
    return obj


def parse(raw):
    config = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(config, dict) and isinstance(config.get("outbounds"), list)
            and all(isinstance(o, dict) and isinstance(o.get("protocol"), str)
                    for o in config["outbounds"]), "配置结构不支持")
    return config


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def direct(out):
    return out["protocol"].lower() in ("freedom", "direct")


def canonical(obj, *names):
    # Go 字段名不区分大小写，拒绝可能覆盖策略的异形字段。
    folded = {n.casefold() for n in names}
    require(isinstance(obj, dict) and all(k in names or k.casefold() not in folded for k in obj),
            "字段大小写冲突或对象格式错误")


def enforce(config):
    candidate = deepcopy(config)
    canonical(candidate, "outbounds")
    count = 0
    for out in candidate["outbounds"]:
        canonical(out, "protocol", "settings", "streamSettings", "targetStrategy",
                  "proxySettings", "sendThrough", "mux")
        require(out["protocol"].lower() not in ("wireguard", "amneziawg"), "拒绝可能改变系统网络的隧道")
        if not direct(out):
            continue
        count += 1
        settings = out.setdefault("settings", {})
        canonical(settings, "finalRules", "redirect", "targetStrategy", "domainStrategy", "ipsBlocked")
        stream = out.setdefault("streamSettings", {})
        canonical(stream, "sockopt", "network", "method", "address", "port", "security")
        sock = stream.setdefault("sockopt", {})
        canonical(sock, "dialerProxy", "domainStrategy", "addressPortStrategy", "v6only", "penetrate")
        canonical(out.get("mux", {}), "enabled")
        require(not any((out.get("proxySettings"), out.get("mux", {}).get("enabled"),
                         sock.get("dialerProxy"), sock.get("addressPortStrategy"), sock.get("v6only"),
                         sock.get("penetrate"), settings.get("redirect"),
                         settings.get("ipsBlocked"), stream.get("address"), stream.get("port"),
                         stream.get("method"))) and stream.get("network", "tcp") in ("raw", "tcp")
                and stream.get("security", "none") in ("none", ""),
                "直连包含代理链、重定向、旧过滤器或特殊传输，无法保证 IPv4")
        if out.get("sendThrough"):
            require(ipaddress.ip_address(out["sendThrough"]).version == 4, "直连源地址非 IPv4")
        # 26.11.9 会把旧策略迁移并覆盖 sockopt。统一使用无回落的原生字段。
        out.pop("targetStrategy", None)
        settings.pop("targetStrategy", None)
        settings.pop("domainStrategy", None)
        sock["domainStrategy"] = "ForceIPv4"
        # 域名策略不处理字面量。最终出口先拦截 IPv6，保留路由及旧规则相对顺序。
        rules = settings.setdefault("finalRules", [])
        require(isinstance(rules, list), "finalRules 格式错误")
        if rules[:1] != [GUARD]:
            rules.insert(0, GUARD)
    require(count, "未找到显式 freedom/direct 出口")
    return candidate


def template(raw):
    if raw is not None:
        return parse(raw)
    # 3x-ui v3.12.0 internal/web/service/config.json 的内置缺省值。
    # 只在确认版本且设置行不存在时使用；回滚时删除新增行。
    return {
        "api": {"services": ["HandlerService", "LoggerService", "StatsService", "RoutingService"], "tag": "api"},
        "inbounds": [{"listen": "127.0.0.1", "port": 62789, "protocol": "tunnel",
                      "settings": {"rewriteAddress": "127.0.0.1"}, "tag": "api"}],
        "log": {"access": "none", "dnsLog": False, "error": "", "loglevel": "warning", "maskAddress": ""},
        "metrics": {"listen": "127.0.0.1:11111", "tag": "metrics_out"},
        "outbounds": [
            {"protocol": "freedom", "settings": {"finalRules": [
                {"action": "block", "ip": ["geoip:private"]}, {"action": "allow"}]}, "tag": "direct"},
            {"protocol": "blackhole", "settings": {}, "tag": "blocked"},
        ],
        "policy": {"levels": {"0": {"statsUserDownlink": True, "statsUserUplink": True}},
                   "system": {"statsInboundDownlink": True, "statsInboundUplink": True,
                              "statsOutboundDownlink": False, "statsOutboundUplink": False}},
        "routing": {"domainStrategy": "AsIs", "rules": [
            {"inboundTag": ["api"], "outboundTag": "api", "type": "field"},
            {"ip": ["geoip:private"], "outboundTag": "blocked", "type": "field"},
            {"outboundTag": "blocked", "protocol": ["bittorrent"], "type": "field"},
        ]},
        "stats": {},
    }


def save(kind, obj):
    STORE.mkdir(mode=0o700, exist_ok=True)
    info = STORE.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "私有目录所有者或权限错误")
    path = STORE / (kind + "-" + uuid.uuid4().hex + ".json")
    data = encode(obj)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    fd = os.open(STORE, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    require(path.read_bytes() == data, "备份回读失败")
    return str(path)


def replace(old, new):
    # 写锁内比较原值，避免覆盖面板并发编辑；只写目标行。
    with closing(sqlite3.connect(DB.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        require(setting(db, KEY) == old, "模板已被并发修改")
        if old is None:
            db.execute("INSERT INTO settings(key,value) VALUES (?,?)", (KEY, new))
        elif new is None:
            db.execute("DELETE FROM settings WHERE key=?", (KEY,))
        else:
            db.execute("UPDATE settings SET value=? WHERE key=?", (new, KEY))
        require(setting(db, KEY) == new, "模板写入校验失败")


def validate(binary, config):
    require(command([binary, "version"]).split()[:2] == [b"Xray", b"26.11.9"],
            "需要 Xray 26.11.9，其他版本可能忽略 finalRules")
    command([binary, "run", "-test", "-format", "json", "-c", "stdin:"], encode(config))


def snapshot(unit):
    proc, _ = panel(unit)
    child, binary = core(proc)
    raw, = read_settings(KEY)
    active = parse((HOME / "bin/config.json").read_bytes())
    require(core(proc) == (child, binary), "读取期间 Xray 进程变化")
    return child, binary, raw, active


def restart(unit, previous, raw, expected):
    command(["systemctl", "restart", unit])
    # 必须有新子进程，连续两次读到期望出口；仅 systemd active 不足以判定成功。
    seen = None
    for _ in range(20):
        time.sleep(1)
        try:
            child, binary, current, active = snapshot(unit)
            require(child != previous and current == raw and active["outbounds"] == expected,
                    "重启后配置不符")
            require(any(own for _, own in listeners(child)), "Xray 未确认 TCP 监听")
            if seen == child:
                validate(binary, active)
                return
            seen = child
        except (Problem, OSError, sqlite3.Error, ValueError):
            seen = None
    raise Problem("重启后未确认新配置")


def stats(config):
    # 仅输出计数，连 tag、监听地址和任意配置字符串也不回显。
    outs = config["outbounds"]
    directs = [o for o in outs if direct(o)]
    return {"入站": len(config.get("inbounds") or []), "出口": len(outs), "直连": len(directs),
            "显式ForceIPv4": sum(((o.get("streamSettings") or {}).get("sockopt") or {}).get("domainStrategy")
                               == "ForceIPv4" for o in directs),
            "首条IPv6拦截": sum(((o.get("settings") or {}).get("finalRules") or [])[:1] == [GUARD]
                              for o in directs)}


def operate(unit, operation, check):
    if operation == "subscription":
        return False, subscription(unit)
    child, binary, raw, active = snapshot(unit)
    source = template(raw)
    summary = {"模板来源": "SQLite" if raw is not None else "内置默认",
               "持久模板": stats(source), "运行快照": stats(active),
               "出口一致": source["outbounds"] == active["outbounds"]}
    if operation == "inspect":
        return False, summary
    if operation == "export":
        if not check:
            summary["节点文件"] = save("export", {"template": source, "runtime": active})
        return True, summary

    require(operation == "ipv4", "操作未授权")
    require(summary["出口一致"], "模板和运行快照出口不同，请先核对漂移")
    candidate = enforce(source)
    runtime = enforce(active)
    require(any(own for _, own in listeners(child)), "Xray 未确认 TCP 监听")
    validate(binary, runtime)
    require(core(panel(unit)[0]) == (child, binary) and read_settings(KEY) == [raw]
            and parse((HOME / "bin/config.json").read_bytes())["outbounds"] == active["outbounds"],
            "校验期间面板、配置或 Xray 进程发生变化")
    # 预演也执行真实二进制静态校验；无差异时绝不备份、写库或重启。
    changed = candidate != source
    if check or not changed:
        summary["执行计划"] = "备份、更新模板并重启" if changed else "无需变更"
        return changed, summary
    new = encode(candidate).decode()
    backup = save("backup", {"original": raw, "applied": new})
    replace(raw, new)
    try:
        restart(unit, child, new, candidate["outbounds"])
    except Exception:
        # 只有当前值仍是本次写入时才允许恢复，避免覆盖他人修改。
        try:
            replace(new, raw)
            restart(unit, child, raw, active["outbounds"])
        except Exception:
            raise Problem("变更失败，回滚未确认，请人工核对 " + backup) from None
        raise Problem("变更失败，已回滚并复查，备份 " + backup) from None
    return True, {"节点备份": backup, "复查出口": stats(runtime)}


def main():
    module = AnsibleModule(argument_spec={
        "unit": {"type": "str", "required": True},
        "operation": {"type": "str", "choices": ["inspect", "export", "ipv4", "subscription"],
                      "required": True},
    }, supports_check_mode=True)
    unit, op = module.params["unit"], module.params["operation"]
    try:
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_@-]*\.service", unit), "服务名称非法")
        # 同一工具的写操作串行化，目录锁无需创建锁文件。
        lock = os.open(DB.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            if op == "ipv4":
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            changed, summary = operate(unit, op, module.check_mode)
        finally:
            os.close(lock)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Problem) else "请检查权限、数据库、配置格式和进程状态"
        module.fail_json(msg="无法判断或操作失败，" + reason)
    module.exit_json(changed=changed, summary=summary)


if __name__ == "__main__":
    main()
