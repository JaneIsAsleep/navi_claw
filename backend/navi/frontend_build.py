"""Validate local web assets before either platform's launcher reuses them."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys


VERSION = 1
STAMP = ".navi-build.json"


def file_digests(directory, *, source=False):
    result = {}
    for folder, names, files in os.walk(directory):
        names[:] = sorted(name for name in names if name not in {"node_modules", ".git", ".cache", "__pycache__"}
                          and not (source and Path(folder) == directory and name == "dist"))
        for name in sorted(files):
            if name in {STAMP, STAMP + ".tmp", ".DS_Store"} or name.endswith(".tsbuildinfo"):
                continue
            path = Path(folder) / name
            result[path.relative_to(directory).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def source_fingerprint(frontend):
    if not (frontend / "index.html").is_file() or not (frontend / "package-lock.json").is_file():
        raise ValueError("前端源码或依赖锁文件缺失，请检查项目目录。")
    values = file_digests(frontend, source=True)
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def output_digests(frontend):
    values = file_digests(frontend / "dist")
    if "index.html" not in values:
        raise ValueError("前端构建未生成 index.html，未记录成功状态。")
    return values


def is_current(frontend):
    fingerprint = source_fingerprint(frontend)
    try:
        state = json.loads((frontend / "dist" / STAMP).read_text(encoding="utf-8"))
        return (isinstance(state, dict) and state.get("version") == VERSION
                and state.get("source") == fingerprint and state.get("outputs") == output_digests(frontend))
    except (OSError, ValueError):
        return False


def record_build(frontend, expected):
    outputs = output_digests(frontend)
    if source_fingerprint(frontend) != expected:
        raise ValueError("构建期间前端源码发生变化，请重新运行启动或准备入口。")
    state = {"version": VERSION, "source": expected, "outputs": outputs}
    target = frontend / "dist" / STAMP
    temporary = target.with_name(STAMP + ".tmp")
    temporary.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(target)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("check", "fingerprint", "record"))
    parser.add_argument("frontend", type=Path)
    parser.add_argument("expected", nargs="?")
    args = parser.parse_args(argv)
    frontend = args.frontend.resolve()
    try:
        if args.operation == "check":
            return 0 if is_current(frontend) else 1
        if args.operation == "fingerprint":
            print(source_fingerprint(frontend))
        else:
            if not args.expected:
                parser.error("record requires the fingerprint captured before the build")
            record_build(frontend, args.expected)
    except (OSError, ValueError) as error:
        print(f"前端构建检查失败：{error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
