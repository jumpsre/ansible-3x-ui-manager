"""Run the actual playbook against isolated local aliases and a fake systemctl."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run(*args, success=True, **settings):
    events.write_text("")
    result = subprocess.run(
        ["ansible-playbook", "-i", str(inventory), "manage.yml", *args],
        cwd=ROOT, env={**env, **settings}, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True,
    )
    if (result.returncode == 0) != success:
        raise AssertionError(result.stdout)
    print("PASS", *args, settings, flush=True)
    return events.read_text().splitlines(), result.stdout


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    events = base / "events"
    mock = base / "systemctl"
    shutil.copyfile(ROOT / "tests/systemctl", mock)
    mock.chmod(0o700)
    env = dict(os.environ, PATH=f"{base}:{os.environ['PATH']}", XUI_TEST_DIR=tmp,
               ANSIBLE_NOCOLOR="1", ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"))
    inventory = base / "local.yml"
    hosts = {"a": {}, "b": {"xui_service": "alt.service"}, "c": {"xui_service": "third"}}
    inventory.write_text(json.dumps({"xui": {
        "vars": {"ansible_connection": "local", "ansible_become": False,
                 "ansible_python_interpreter": sys.executable},
        "hosts": hosts,
    }}))
    for name in ["x-ui", "alt", "third"]:
        (base / f"{name}.service").write_text("inactive\n")

    log, output = run()
    assert log == ["show x-ui.service", "show alt.service", "show third.service"]
    assert "ActiveState=inactive" in output and "changed=1" not in output
    one = ["--limit", "a"]
    show = "show x-ui.service"
    log, output = run(*one, "--check", "-e", "xui_action=start")
    assert log == [show] and "Would start" in output and "changed=1" in output
    for action in ("start", "stop"):
        args = [*one, "-e", f"xui_action={action}"]
        assert run(*args)[0] == [show, f"{action} x-ui.service", show]
        assert run(*args)[0] == [show, show]

    restart = ["-e", "xui_action=restart", "-e", "xui_batch=2"]
    log, _ = run(*restart)
    for offset, verb in [(0, "show"), (2, "restart"), (4, "show")]:
        assert sorted(log[offset:offset+2]) == [f"{verb} alt.service", f"{verb} x-ui.service"]
    assert log[6:] == ["show third.service", "restart third.service", "show third.service"]
    for fault in ("MOCK_FAIL", "MOCK_STUCK"):
        log, _ = run(*restart, success=False, **{fault: "alt.service"})
        assert "restart alt.service" in log and "third.service" not in " ".join(log)
        if fault == "MOCK_STUCK":
            assert log.count("show alt.service") > 2
    assert run(*one, "-e", "xui_action=restart", MOCK_LOAD="not-found", success=False)[0] == [show]
    for invalid in ["xui_action=reload", "xui_batch=0", "xui_batch=50%", "xui_service=--all"]:
        log, output = run("-e", invalid, success=False)
        assert not log and "Expected xui_action" in output
    print("All assertions passed")
