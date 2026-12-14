"""用已安装依赖的两个官方 frontend 目录验证角色输出，无需安装或下载组件。"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from policy import enforce


def check(frontend, panel, core):
    source = {"outbounds": [{"protocol": "freedom", "tag": "direct",
                             "settings": {"targetStrategy": "ForceIPv4"}}]}
    outbound, = enforce(source, panel=panel, core=core)["outbounds"]
    # 放在上游测试目录下以复用该版本的 Vitest 配置、别名和 UI providers。
    with tempfile.TemporaryDirectory(prefix="ansible-", dir=frontend / "src/test") as tmp:
        folder = Path(tmp)
        spec = folder / "outbound_form.test.tsx"
        shutil.copy(Path(__file__).with_name(spec.name), spec)
        (folder / "fixture.json").write_text(json.dumps(dict(panel=panel, outbound=outbound)))
        subprocess.run(["node", "node_modules/vitest/vitest.mjs", "run", str(spec.relative_to(frontend))],
                       cwd=frontend, check=True, timeout=120)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frontend_342", type=Path)
    parser.add_argument("frontend_3120", type=Path)
    args = parser.parse_args()
    check(args.frontend_342.resolve(), "3.4.2", "26.6.27")
    check(args.frontend_3120.resolve(), "3.12.0", "26.11.9")
