#!/usr/bin/env python3
"""用原 SSH 程序执行登录探测，仅把错误类别交回 Ansible。"""
import os
import subprocess
import sys


def main(args):
    # Ansible 的 ssh_args、端口、认证和代理参数均原样传递。
    marker = "--xui-login-executable"
    if args.count(marker) != 1:
        return 85
    i = args.index(marker)
    if i + 1 >= len(args):
        return 85
    executable = args[i + 1]
    try:
        command = [executable, "-o", "ConnectionAttempts=1", "-o", "NumberOfPasswordPrompts=1",
                   *args[:i], *args[i + 2:]]
        proc = subprocess.run(command,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              env=dict(os.environ, LC_ALL="C"), timeout=20)
    except subprocess.TimeoutExpired:
        return 83
    except OSError:
        return 84
    if proc.returncode == 0:
        return 0
    error = proc.stderr.lower()
    if b"host key verification failed" in error or b"host identification has changed" in error:
        return 81
    if b"askpass" in error and (b"exec(" in error or b"not found" in error):
        return 84
    if any(text in error for text in (b"permission denied", b"authentication failed",
                                       b"too many authentication failures", b"no supported authentication")):
        return 82
    if any(text in error for text in (b"timed out", b"refused", b"reset", b"closed",
                                       b"could not resolve", b"no route to host", b"proxy error")):
        return 83
    return 85


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
