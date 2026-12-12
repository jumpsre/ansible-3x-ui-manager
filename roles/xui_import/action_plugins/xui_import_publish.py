"""在控制端核对已有加密变量或原子发布单台主机的新密文。

严禁修改或覆盖已有 host_vars 文件。结果只返回状态与脱敏后的中文说明，
不返回明文、密文、其它变量名或解析异常文本。
"""
import os
import stat
import tempfile

import yaml
from ansible.errors import AnsibleError
from ansible.module_utils.common.text.converters import to_bytes, to_text
from ansible.module_utils.parsing.convert_bool import boolean
from ansible.parsing.vault import EncryptedString, VaultLib, VaultSecret, is_encrypted
from ansible.parsing.yaml.dumper import AnsibleDumper
from ansible.plugins.action import ActionBase

KEYS = ("xui_api_origin", "xui_api_base_path", "xui_api_token")
MAX_BYTES = 1 << 20


class _Stop(Exception):
    """携带可直接展示的脱敏中文原因。"""


class _TooLarge(Exception):
    """已有文件超过大小上限。"""


def _dump(data):
    # 与 to_nice_yaml 的默认格式一致。
    return yaml.dump(data, Dumper=AnsibleDumper, indent=4, allow_unicode=True,
                     default_flow_style=False)


def _read(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise _TooLarge()
    return info, raw


def _same_file(a, b):
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) == (b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns)


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class ActionModule(ActionBase):
    _requires_connection = False
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        args = self._task.args
        try:
            explicit_key = boolean(args.get("explicit_key", False), strict=False)
            result.update(self._publish(args["path"], args["data"], args["password"], explicit_key))
        except _Stop as stop:
            result.update(changed=False, xui_error=str(stop))
        return result

    def _publish(self, path, data, password, explicit_key):
        name = os.path.basename(path)
        rel = "inventory/host_vars/" + name
        if not isinstance(data, dict) or sorted(data) != sorted(KEYS) or not all(isinstance(data[k], str) for k in KEYS):
            raise _Stop("内部数据不完整，未写入任何文件")
        vault = VaultLib([("default", VaultSecret(to_bytes(password)))])
        check = self._task.check_mode
        try:
            before = os.lstat(path)
        except FileNotFoundError:
            before = None

        if before is not None:
            return self._inspect_existing(path, rel, before, data, vault, explicit_key)

        if check:
            return dict(changed=True, xui_state="new", xui_report=f"预演：将创建加密变量文件：{rel}")

        cipher = to_bytes(vault.encrypt(_dump(dict(data)), vault_id="default"))
        directory = os.path.dirname(path)
        self._ensure_dir(directory)
        fd, temp = tempfile.mkstemp(prefix=".xui-", dir=directory)
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(cipher)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                # 硬链接在目标已存在时失败，包括目录和悬空链接，绝不覆盖已有文件。
                os.link(temp, path)
            except FileExistsError:
                raise _Stop(f"{rel} 在发布期间已存在，已保留原文件，请人工核对后重试")
            _fsync_dir(directory)
        finally:
            if os.path.lexists(temp):
                os.unlink(temp)

        self._verify(path, rel, data, vault)
        return dict(changed=True, xui_state="new", xui_report=f"已创建加密变量文件：{rel}")

    def _inspect_existing(self, path, rel, before, data, vault, explicit_key):
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or (before.st_mode & 0o777) != 0o600 or before.st_nlink != 1):
            raise _Stop(f"{rel} 须为本人的 0600 单硬链接普通文件，已保留原文件，请核对文件类型和权限")
        try:
            info, raw = _read(path)
        except _TooLarge:
            raise _Stop(f"{rel} 超过 1 MiB 大小上限，已保留原文件，请人工核对")
        except OSError:
            raise _Stop(f"{rel} 无法以普通文件方式读取，已保留原文件，请核对文件类型和权限")
        if not _same_file(info, before) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _Stop(f"{rel} 在核对期间发生变化，已保留原文件，请重试")

        if explicit_key:
            key_desc = "XUI_VAULT_PASSWORD_FILE 指定的控制端密码文件"
        else:
            key_desc = "默认控制端密码文件 ~/.config/ansible/vault_pass（未设置 XUI_VAULT_PASSWORD_FILE）"

        if not is_encrypted(raw):
            raise _Stop(
                f"{rel} 不是有效的 Ansible Vault 密文（可能为空文件或明文 YAML），已保留原文件，未自动覆盖。"
                f"请人工核对后使用{key_desc}执行 ansible-vault encrypt，或确认后将该文件移出 inventory/host_vars 再重新导入"
            )
        try:
            plain = to_text(vault.decrypt(raw), errors="surrogate_or_strict")
        except (AnsibleError, UnicodeError):
            raise _Stop(
                f"{rel} 无法用{key_desc}解密（注意：--ask-vault-pass 仅用于解密 SSH 组变量 Vault，不会用于 host_vars），"
                f"可能是加密密码不一致或密文损坏，已保留原文件，未自动覆盖。"
                f"请核对密码是否一致，必要时执行 ansible-vault rekey --new-vault-password-file <控制端密码文件> {rel}，"
                f"或人工核对后将其移出 inventory/host_vars 再重新导入"
            )
        try:
            old = self._loader.load(plain, file_name=path, show_content=False)
        except Exception:  # 不展示解析异常，避免带出文件片段。
            raise _Stop(f"{rel} 解密后不是有效的 YAML，已保留原文件，未自动覆盖。请使用 ansible-vault edit {rel} 核对修正后重试")
        if old is None:
            raise _Stop(
                f"{rel} 是不含任何变量的空占位 Vault 文件（可能为空、仅含 --- 或注释），已保留原文件，未自动覆盖。"
                f"请先用 ansible-vault view {rel} 确认无需保留内容，再将其移出 inventory/host_vars（或备份至仓库外受保护目录）后重新导入，"
                f"也可使用 ansible-vault edit {rel} 手动维护"
            )
        if not isinstance(old, dict):
            raise _Stop(f"{rel} 解密后不是有效的 YAML 变量映射，已保留原文件，未自动覆盖。请使用 ansible-vault edit {rel} 核对修正后重试")

        inline_vault = [k for k in KEYS if k in old and isinstance(old[k], EncryptedString)]
        if inline_vault:
            raise _Stop(
                f"{rel} 中的 {'、'.join(inline_vault)} 使用了内联 Vault 密文，无法与导入结果直接比对，已保留原文件，未自动覆盖。"
                f"请使用 ansible-vault edit {rel} 人工核对"
            )

        missing = [k for k in KEYS if k not in old]
        differ = [k for k in KEYS if k in old and (not isinstance(old[k], str) or old[k] != data[k])]
        if not missing and not differ:
            has_extra = any(k not in KEYS for k in old)
            suffix = "（保留已有文件中的其它变量）" if has_extra else ""
            return dict(changed=False, xui_state="same",
                        xui_report=f"{rel} 中三项 API 变量与安装结果一致，未修改{suffix}")

        if differ and missing:
            reason = f"中 {'、'.join(differ)} 与安装结果存在差异，且缺少 {'、'.join(missing)}"
        elif differ:
            reason = f"中 {'、'.join(differ)} 与安装结果存在差异"
        else:
            reason = f"缺少导入所需变量（{'、'.join(missing)}）"
        raise _Stop(
            f"{rel} {reason}，已保留原文件，未自动覆盖。"
            f"请人工核对后使用 ansible-vault edit {rel} 更新，或确认无需保留后将其移出 inventory/host_vars 再重新导入"
        )

    @staticmethod
    def _ensure_dir(directory):
        try:
            os.mkdir(directory, 0o700)
            os.chmod(directory, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or (info.st_mode & 0o777) != 0o700):
            raise _Stop("inventory/host_vars 须为本人的 0700 目录，未写入任何文件")

    def _verify(self, path, rel, data, vault):
        try:
            _, raw = _read(path)
            written = self._loader.load(to_text(vault.decrypt(raw), errors="surrogate_or_strict"),
                                        file_name=path, show_content=False)
            ok = (isinstance(written, dict)
                  and set(written.keys()) == set(KEYS)
                  and all(isinstance(written[k], str) and written[k] == data[k] for k in KEYS))
        except Exception:
            ok = False
        if not ok:
            raise _Stop(f"{rel} 写入后复核失败，请人工核对")
