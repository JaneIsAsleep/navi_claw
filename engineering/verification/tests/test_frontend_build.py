"""Source updates and damaged bundles must not silently reuse an old UI."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

from navi.frontend_build import STAMP, is_current, record_build, source_fingerprint


ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def frontend(tmp_path):
    folder = tmp_path / "中文 path" / "frontend"
    for name, content in {"index.html": "entry", "package-lock.json": "{}", "src/App.tsx": "old",
                          "public/icon.svg": "icon", "vite.config.ts": "config", "dist/index.html": "built",
                          "dist/assets/app.js": "old bundle"}.items():
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    return folder


@pytest.mark.parametrize("changed", ["src/App.tsx", "public/icon.svg", "package-lock.json", "vite.config.ts", ".env.local"])
def test_source_changes_even_with_old_timestamp_require_rebuild(frontend, changed):
    record_build(frontend, source_fingerprint(frontend))
    file = frontend / changed
    file.write_text("updated", encoding="utf-8")
    os.utime(file, (1, 1))
    assert not is_current(frontend)


def test_source_removal_and_broken_output_require_rebuild(frontend):
    record_build(frontend, source_fingerprint(frontend))
    (frontend / "public/icon.svg").unlink()
    assert not is_current(frontend)
    record_build(frontend, source_fingerprint(frontend))
    (frontend / "dist/assets/app.js").write_text("truncated", encoding="utf-8")
    assert not is_current(frontend)
    record_build(frontend, source_fingerprint(frontend))
    (frontend / "dist/assets/app.js").unlink()
    assert not is_current(frontend)


def test_legacy_or_failed_build_never_becomes_current(frontend):
    assert not is_current(frontend)  # index.html alone does not prove freshness.
    before = source_fingerprint(frontend)
    (frontend / "src/App.tsx").write_text("changed while compiling", encoding="utf-8")
    with pytest.raises(ValueError, match="构建期间"):
        record_build(frontend, before)
    assert not is_current(frontend)
    (frontend / "dist/index.html").unlink()
    with pytest.raises(ValueError, match="未生成"):
        record_build(frontend, source_fingerprint(frontend))


def test_unchanged_checkout_reuses_bundle_despite_dependency_and_cache_files(frontend):
    record_build(frontend, source_fingerprint(frontend))
    for name in ("node_modules/ignored.js", "tsconfig.tsbuildinfo"):
        file = frontend / name
        file.parent.mkdir(exist_ok=True)
        file.write_text("generated", encoding="utf-8")
    assert is_current(frontend)
    (frontend / "dist" / STAMP).write_text("invalid JSON", encoding="utf-8")
    assert not is_current(frontend)


@pytest.mark.skipif(os.name != "nt", reason="Exercises the native Windows setup function")
def test_windows_setup_rebuilds_on_updates_reuses_unchanged_and_rejects_failure(frontend):
    tools = frontend.parent / "tools"
    tools.mkdir()
    calls = tools / "calls.json"
    builder = tools / "builder.py"
    builder.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "out=Path(__file__).with_name('calls.json')\n"
        "calls=json.loads(out.read_text()) if out.exists() else []\n"
        "calls.append(sys.argv[1:]); out.write_text(json.dumps(calls))\n"
        "if sys.argv[1:]==['run','build'] and (Path.cwd()/'fail-build').exists(): raise SystemExit(1)\n"
        "if sys.argv[1:]==['run','build']:\n"
        "    (Path.cwd()/'dist/index.html').write_text('new build')\n"
        "    (Path.cwd()/'dist/assets/app.js').write_text((Path.cwd()/'src/App.tsx').read_text())\n",
        encoding="utf-8",
    )
    (tools / "npm.cmd").write_text(f'@echo off\n"{sys.executable}" "{builder}" %*\nexit /b %errorlevel%\n', encoding="utf-8")

    def ps_literal(path):
        return "'" + str(path).replace("'", "''") + "'"

    script = tools / "check.ps1"
    script.write_text(
        "$ErrorActionPreference='Stop'\nchcp 65001 >$null\n"
        f"$source=[IO.File]::ReadAllText({ps_literal(ROOT / 'windows/navi-windows.ps1')})\n"
        "$tokens=$null; $errors=$null\n"
        "$ast=[Management.Automation.Language.Parser]::ParseInput($source,[ref]$tokens,[ref]$errors)\n"
        "$function=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Ensure-Frontend'},$true)\n"
        "Invoke-Expression $function.Extent.Text\n"
        f"$Python={ps_literal(Path(sys.executable))}\n"
        f"$FrontendBuildState={ps_literal(ROOT / 'backend/navi/frontend_build.py')}\n"
        f"$Frontend={ps_literal(frontend)}\n"
        f"function Ensure-Node {{ return {ps_literal(tools)} }}\n"
        "Ensure-Frontend\n",
        encoding="utf-8-sig",
    )

    def setup():
        return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                              capture_output=True, timeout=30, env={**os.environ, "PYTHONUTF8": "1"})

    assert setup().returncode == 0
    assert is_current(frontend)
    first_calls = json.loads(calls.read_text())
    assert first_calls == [["ci"], ["run", "build"]]
    assert setup().returncode == 0
    assert json.loads(calls.read_text()) == first_calls
    (frontend / "src/App.tsx").write_text("updated UI", encoding="utf-8")
    assert setup().returncode == 0
    assert (frontend / "dist/assets/app.js").read_text() == "updated UI"
    assert len(json.loads(calls.read_text())) == 4
    (frontend / "fail-build").write_text("failure", encoding="utf-8")
    assert setup().returncode != 0
    assert not is_current(frontend)
    (frontend / "fail-build").unlink()
    (frontend / "src/App.tsx").write_text("recovered UI", encoding="utf-8")
    assert setup().returncode == 0 and is_current(frontend)


def test_posix_setup_rebuilds_old_bundle_and_reuses_verified_output(frontend):
    shell = shutil.which("sh")
    if shell is None and os.name == "nt" and shutil.which("git"):
        candidate = Path(shutil.which("git")).parent.parent / "bin/sh.exe"
        shell = str(candidate) if candidate.exists() else None
    if shell is None:
        pytest.skip("No POSIX shell available")
    root = frontend.parent
    helper = root / "backend/navi/frontend_build.py"
    helper.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "backend/navi/frontend_build.py", helper)
    tools = root / "shell tools"
    tools.mkdir()

    def shell_path(path):
        value = path.as_posix()
        return "/" + value[0].lower() + value[2:] if os.name == "nt" else value

    # The setup function is real; only npm is replaced to avoid downloads.
    (tools / "npm").write_text(
        '#!/bin/sh\nset -eu\nprintf "%s\\n" "$*" >> "$NAVI_ROOT/npm-calls"\n'
        'if [ "$*" = "run build" ] && [ -f fail-build ]; then exit 1; fi\n'
        'if [ "$*" = "run build" ]; then cp src/App.tsx dist/assets/app.js; fi\n', encoding="utf-8")
    (tools / "npm").chmod(0o755)
    source = (ROOT / "setup").read_text(encoding="utf-8")
    function = "ensure_frontend() {" + source.split("ensure_frontend() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    script = tools / "check.sh"
    script.write_text(
        "#!/bin/sh\nset -eu\n"
        f"export NAVI_ROOT={shlex.quote(shell_path(root))}\n"
        f"PYTHON={shlex.quote(shell_path(Path(sys.executable)))}\n"
        f"export PATH={shlex.quote(shell_path(tools))}:\"$PATH\"\n"
        "ensure_node() { :; }\n" + function + "ensure_frontend\n", encoding="utf-8")

    def setup():
        return subprocess.run([shell, shell_path(script)], capture_output=True, timeout=30,
                              env={**os.environ, "PYTHONUTF8": "1"})

    first = setup()
    assert first.returncode == 0, first.stderr.decode(errors="replace")
    assert is_current(frontend)
    calls = (root / "npm-calls").read_text()
    assert calls.splitlines() == ["ci", "run build"]
    assert setup().returncode == 0
    assert (root / "npm-calls").read_text() == calls
    (frontend / "src/App.tsx").write_text("source update", encoding="utf-8")
    assert setup().returncode == 0
    assert (frontend / "dist/assets/app.js").read_text() == "source update"
    (frontend / "fail-build").write_text("failure", encoding="utf-8")
    assert setup().returncode != 0 and not is_current(frontend)
