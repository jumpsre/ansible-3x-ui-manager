"""Exercise a supplied 26.11.9 binary using loopback listeners only."""
from contextlib import closing
import ipaddress
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

from policy import enforce


def encode(config):
    return json.dumps(config).encode()


def validate(binary, config):
    subprocess.run([binary, "run", "-test", "-format", "json", "-c", "stdin:"],
                   input=encode(config), capture_output=True, timeout=45, check=True)


binary = Path(sys.argv[1]).resolve()
assert subprocess.check_output([binary, "version"]).split()[:2] == [b"Xray", b"26.11.9"]
try:
    validate(binary, {"outbounds": [{"protocol": "invalid"}]})
except subprocess.CalledProcessError:
    print("PASS invalid configuration rejected")
else:
    raise AssertionError("invalid configuration accepted")


def endpoint(host, port):
    try:
        ip = ipaddress.ip_address(host)
        address = bytes([1 if ip.version == 4 else 4]) + ip.packed
    except ValueError:
        address = bytes([3, len(host)]) + host.encode()
    return address + port.to_bytes(2, "big")


def probe(host, udp, allowed):
    with closing(socket.socket(socket.AF_INET6 if host in ("::1", "v6.test") else socket.AF_INET,
                               socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)) as target:
        target.bind(("::1" if target.family == socket.AF_INET6 else "127.0.0.1", 0))
        if not udp:
            target.listen()
        target.settimeout(0.8 if allowed else 2)
        addr = endpoint(host, target.getsockname()[1])
        with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
            client.sendall(b"\x05\x01\x00")
            assert client.recv(2) == b"\x05\x00"
            if udp:
                client.sendall(b"\x05\x03\x00" + endpoint("127.0.0.1", 0))
                reply = client.recv(10, socket.MSG_WAITALL)
                assert reply[:2] == b"\x05\x00"
                with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sender:
                    sender.sendto(b"\0\0\0" + addr + b"test", ("127.0.0.1", int.from_bytes(reply[-2:], "big")))
            else:
                client.sendall(b"\x05\x01\x00" + addr + b"test")
            # 以目标是否收到连接/数据判定，不能只检查 SOCKS 握手。
            try:
                if udp:
                    assert target.recv(10) == b"test"
                else:
                    target.accept()[0].close()
            except TimeoutError:
                assert not allowed, (host, udp)
            else:
                assert allowed, (host, udp)
            print("PASS", "udp" if udp else "tcp", host, allowed, flush=True)


with closing(socket.socket()) as reserve:
    reserve.bind(("127.0.0.1", 0))
    port = reserve.getsockname()[1]

config = {
    "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks",
                  "settings": {"udp": True, "ip": "127.0.0.1"}}],
    "dns": {"hosts": {"dual.test": ["::1", "127.0.0.1"], "v6.test": "::1"},
            "servers": ["127.0.0.1"]},
    "routing": {"rules": [{"type": "field", "network": "tcp,udp", "outboundTag": "other"}]},
    "outbounds": [{"protocol": "freedom"}, {"protocol": "direct", "tag": "other",
                   "settings": {"finalRules": [{"action": "allow"}]}, "targetStrategy": "UseIPv6"}],
}
for restricted in (False, True):
    candidate = enforce(config) if restricted else config
    validate(binary, candidate)
    with subprocess.Popen([binary, "run", "-format", "json", "-c", "stdin:"],
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as proc:
        try:
            proc.stdin.write(encode(candidate))
            proc.stdin.close()
            time.sleep(0.5)
            assert proc.poll() is None
            for udp in (False, True):
                probe("::1", udp, not restricted)
                probe("v6.test", udp, not restricted)
                if restricted:
                    probe("127.0.0.1", udp, True)
                    probe("dual.test", udp, True)
            assert proc.poll() is None
        finally:
            proc.terminate()
