"""Build and test a local macOS ARM64 trial kit. No upload or global install."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess as sp
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
KIT = 'agentic-git-trial-macos-arm64'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'target')
    options = parser.parse_args()
    if not __debug__ or platform.system() != 'Darwin' or platform.machine() != 'arm64':
        parser.error('Build the native trial on an Apple Silicon Mac with Python assertions enabled.')
    binary = ROOT / 'target/release/agentic-git'
    sp.run(['/usr/bin/lipo', binary, '-verify_arch', 'arm64'], check=True)
    sp.run(['/usr/bin/codesign', '--verify', binary], check=True)
    files = {
        'bin/agentic-git': binary,
        'demo/reliability.py': ROOT / 'demo/reliability.py',
        'demo/recovery-trial.py': ROOT / 'demo/recovery-trial.py',
        'demo/trial-results.py': ROOT / 'demo/trial-results.py',
        'demo/playground.sh': ROOT / 'demo/playground.sh',
        'demo/playground.bash': ROOT / 'demo/playground.bash',
        'demo/playground-hint.py': ROOT / 'demo/playground-hint.py',
        'README.zh-TW.md': ROOT / 'demo/TRIAL.zh-TW.md',
        'start.command': ROOT / 'demo/start.command',
        'LICENSE': ROOT / 'LICENSE',
        'NOTICE': ROOT / 'NOTICE',
    }
    contents = {name: path.read_bytes() for name, path in files.items()}
    contents['SHA256SUMS'] = ''.join(f'{digest(b)}  {n}\n' for n, b in contents.items()).encode()
    out = options.output_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        archive = Path(tmp) / (KIT + '.zip')
        with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as z:
            for name, data in contents.items():
                info = zipfile.ZipInfo(KIT + '/' + name)
                info.create_system = 3
                info.external_attr = (0o100755 if name in ('bin/agentic-git', 'start.command')
                                      else 0o100644) << 16
                z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        unpack = Path(tmp) / '試用 資料'
        sp.run(['/usr/bin/ditto', '-x', '-k', archive, unpack], check=True)
        kit = unpack / KIT
        for name, data in contents.items():
            assert (kit / name).read_bytes() == data
        assert (kit / 'start.command').stat().st_mode & 0o111
        p = sp.run([kit / 'start.command', '--self-test'], cwd=unpack, text=True,
                   check=True, stdout=sp.PIPE, timeout=120)
        result = json.loads(p.stdout)
        assert result == dict(mode='self_test', scenarios=3, ok=True, participant_count=0)
        # The packaged tool must accept this self-test without counting
        # anyone or inferring a completion rate.
        record = unpack / '自測 結果.json'
        record.write_text(p.stdout, encoding='utf-8')
        report = sp.run(['/usr/bin/python3', '-IB', kit / 'demo/trial-results.py', '--json', record],
                        cwd=unpack, text=True, stdout=sp.PIPE, timeout=10)
        summary = json.loads(report.stdout)
        assert report.returncode == 3 and summary['status'] == 'no_guided_results'
        assert summary['self_tests'] == 1 and summary['guided'] == 0
        assert summary['unique_participants'] is None and summary['completion_rate'] is None
        assert not (kit / 'target').exists()
        path = out / archive.name
        if path.exists() or path.is_symlink():
            if path.is_symlink() or path.read_bytes() != archive.read_bytes():
                parser.error('A different kit already exists. Select a new --output-dir.')
        else:
            with path.open('xb') as dest:
                dest.write(archive.read_bytes())
        print(json.dumps(dict(path=str(path), sha256=digest(path.read_bytes()), **result)))


if __name__ == '__main__':
    main()
