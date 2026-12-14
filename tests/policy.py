"""Exercise only the production YAML/Jinja policy with synthetic data."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def enforce(config, ok=True, panel="3.12.0", core="26.11.9"):
    with tempfile.TemporaryDirectory() as tmp:
        play = Path(tmp, "policy.yml")
        dest = Path(tmp, "out.json")
        play.write_text(json.dumps([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": {"_xui_source": config, "_panel_version": panel, "_core_version": core,
                     "ansible_python_interpreter": sys.executable},
            "tasks": [
                {"ansible.builtin.import_role": {"name": "xui_config", "tasks_from": "policy"}},
                {"ansible.builtin.copy": {"dest": str(dest), "mode": "0600",
                                          "content": "{{ _xui_candidate | to_json }}"}},
            ],
        }]))
        result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)],
                                env={**os.environ, "ANSIBLE_ROLES_PATH": str(ROOT / "roles")},
                                cwd=ROOT, capture_output=True, text=True, timeout=45)
        assert (result.returncode == 0) == ok, (config, result.stdout, result.stderr)
        if ok:
            return json.loads(dest.read_text())
        assert "出口策略校验失败" in result.stdout, result.stdout


if __name__ == "__main__":
    default = json.loads((ROOT / "tests/default.json").read_text())
    candidate = enforce(default)
    assert candidate["outbounds"][0]["settings"]["finalRules"][1]["ip"] == ["geoip:private"]
    assert enforce(candidate) == candidate
    # 核心版本相同或面板版本相同都不足以选择旧表单字段。
    for panel, core in (("3.12.0", "26.6.27"), ("3.4.2", "26.11.9")):
        assert enforce(default, panel=panel, core=core) == candidate
    for bad in ({"protocol": "blackhole"}, {"sendThrough": "::1"}, {"settings": {"redirect": "[::1]:80"}},
                {"streamSettings": {"sockopt": {"dialerProxy": "chain"}}},
                {"proxySettings": {"tag": "chain"}}, {"Settings": {}}, {"TargetStrategy": "UseIPv6"},
                {"settings": {"DomainStrategy": "UseIPv6"}}, {"settings": {"TargetStrategy": "UseIPv6"}},
                {"settings": {"FinalRules": []}}, {"streamSettings": {"sockopt": {"V6ONLY": True}}},
                {"settings": {"finalRules": {}}}, {"mux": {"enabled": True}}, {"sendThrough": "256.0.0.1"}):
        enforce({"outbounds": [{"protocol": "freedom", **bad}]}, ok=False)
    enforce({"outbounds": [{"protocol": "direct"}, {"protocol": "wireguard"}]}, ok=False)
    enforce({"outbounds": [{"protocol": "direct", "sendThrough": "192.0.2.1"}]})
    print("PASS policy")
