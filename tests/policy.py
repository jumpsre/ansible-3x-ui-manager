"""Exercise only the production YAML/Jinja policy with synthetic data."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def enforce(config, ok=True):
    with tempfile.TemporaryDirectory() as tmp:
        play = Path(tmp, "policy.yml")
        dest = Path(tmp, "out.json")
        play.write_text(json.dumps([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": {"_xui_source": config, "ansible_python_interpreter": sys.executable},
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
        assert "Assertion failed" in result.stdout, result.stdout


if __name__ == "__main__":
    default = json.loads((ROOT / "roles/xui_config/vars/default.json").read_text())
    candidate = enforce(default)
    assert candidate["outbounds"][0]["settings"]["finalRules"][1]["ip"] == ["geoip:private"]
    assert enforce(candidate) == candidate
    for bad in ({"protocol": "blackhole"}, {"sendThrough": "::1"}, {"settings": {"redirect": "[::1]:80"}},
                {"streamSettings": {"sockopt": {"dialerProxy": "chain"}}},
                {"proxySettings": {"tag": "chain"}}, {"Settings": {}}, {"TargetStrategy": "UseIPv6"},
                {"settings": {"FinalRules": []}}, {"streamSettings": {"sockopt": {"V6ONLY": True}}},
                {"settings": {"finalRules": {}}}, {"mux": {"enabled": True}}, {"sendThrough": "256.0.0.1"}):
        enforce({"outbounds": [{"protocol": "freedom", **bad}]}, ok=False)
    enforce({"outbounds": [{"protocol": "direct"}, {"protocol": "wireguard"}]}, ok=False)
    enforce({"outbounds": [{"protocol": "direct", "sendThrough": "192.0.2.1"}]})
    print("PASS policy")
