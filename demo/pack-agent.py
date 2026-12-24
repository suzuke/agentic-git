"""Build and smoke-test a local macOS arm64 CLI bundle for unattended clients."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess as sp
from tempfile import TemporaryDirectory
import zipfile

from agent_verify import FILES, manifest

ROOT = Path(__file__).resolve().parents[1]
KIT = 'agentic-git-macos-arm64'


def contents():
    binary = ROOT / 'target/release/agentic-git'
    sp.run(['/usr/bin/lipo', binary, '-verify_arch', 'arm64'], check=True)
    sp.run(['/usr/bin/codesign', '--verify', '--strict', binary], check=True)
    sources = {
        'bin/agentic-git': binary, 'verify': ROOT / 'demo/agent_verify.py',
        'README.md': ROOT / 'demo/AGENT.md', 'LICENSE': ROOT / 'LICENSE', 'NOTICE': ROOT / 'NOTICE',
    }
    for name in FILES:
        if name.startswith('checks/'):
            sources[name] = ROOT / 'demo' / Path(name).name
    assert set(sources) == set(FILES)
    files = {name: sources[name].read_bytes() for name in FILES}
    files['SHA256SUMS'] = manifest(files.__getitem__)
    return files


def write_bundle(archive, files):
    with zipfile.ZipFile(archive, 'x') as bundle:
        for name, data in files.items():
            info = zipfile.ZipInfo(KIT + '/' + name)
            info.create_system = 3
            mode = 0o755 if name in ('bin/agentic-git', 'verify') else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            bundle.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)


def test_bundle(archive, tmp, files):
    dest = tmp / '給 Agent 測試'
    sp.run(['/usr/bin/ditto', '-x', '-k', archive, dest], check=True)
    kit = dest / KIT
    cli = kit / 'bin/agentic-git'
    assert all((kit / name).read_bytes() == data for name, data in files.items())
    assert os.access(cli, os.X_OK)
    sp.run(['/usr/bin/codesign', '--verify', '--strict', cli], check=True)
    home = tmp / 'empty home'
    home.mkdir()
    other = tmp / 'unused'
    env = dict(PATH='/usr/bin:/bin', HOME=str(home), TMPDIR=str(tmp),
               AGENTIC_GIT_HOME=str(other), AGENTIC_GIT_BYPASS='1',
               AGENTIC_GIT_BIN=str(other), AGENTIC_GIT_TEST_BIN=str(other),
               PYTHONPATH=str(other), GIT_INDEX_FILE=str(other))

    def invoke(*args):
        return sp.run([kit / 'verify', *args], cwd=tmp, env=env, stdin=sp.DEVNULL,
                      capture_output=True, text=True, timeout=150)

    result = invoke()
    assert result.returncode == 0 and not result.stderr, result.stderr[-500:]
    report = json.loads(result.stdout)
    assert report['ok'] is True and report['live_cli_tested'] is False
    assert report['scope'] == 'agent-session' and 'codex_native' not in report
    assert report['binary_sha256'] == hashlib.sha256(files['bin/agentic-git']).hexdigest()
    check, = report['checks']
    assert check['name'] == 'agent-session' and check['exit_code'] == 0
    assert not other.exists() and not (kit / 'target').exists()
    assert {str(p.relative_to(kit)) for p in kit.rglob('*') if p.is_file()} == set(files)
    # Only the extracted copy is modified. A broken check or an incomplete
    # manifest must fail before launching the CLI or an optional sandbox probe.
    bad = invoke('--binary', other)
    assert bad.returncode == 2 and not bad.stdout
    for name in ('checks/reliability.py', 'SHA256SUMS'):
        path = kit / name
        path.write_bytes(b'')
        bad = invoke('--require-codex-native')
        assert bad.returncode == 1
        error = json.loads(bad.stdout)
        assert error['error'] == 'integrity' and error['ok'] is False
        assert not error['checks'] and error['codex_native']['status'] == 'not_run'
        path.write_bytes(files[name])
    assert not other.exists()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'target')
    args = parser.parse_args()
    if not __debug__ or platform.system() != 'Darwin' or platform.machine() != 'arm64':
        parser.error('Build on Apple Silicon macOS with Python assertions enabled.')
    out = args.output_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    files = contents()
    # The smoke test uses this directory as its private TMPDIR. Keep the
    # owner's task receipt out of the source checkout even when out is target/.
    with TemporaryDirectory(prefix='ag-pack-') as tmp:
        folder = Path(tmp).resolve()
        archive = folder / (KIT + '.zip')
        write_bundle(archive, files)
        report = test_bundle(archive, folder, files)
        path = out / archive.name
        if path.is_symlink() or path.exists():
            if path.is_symlink() or not path.is_file() or path.read_bytes() != archive.read_bytes():
                parser.error('A different bundle exists. Select a new --output-dir.')
        else:
            with path.open('xb') as handle:
                handle.write(archive.read_bytes())
        print(json.dumps(dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                              verification=report), sort_keys=True))


if __name__ == '__main__':
    main()
