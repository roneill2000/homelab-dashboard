#!/usr/bin/env python3
"""Install gpu-jobd on Proxmox. Run only when Ryan asks for the live install."""
import argparse
import datetime
import json
import py_compile
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / 'gpu-jobd.py'
UNIT = HERE.parent / 'systemd' / 'gpu-jobd.service'

REMOTE = r'''
import datetime, json, os, pathlib, shutil, subprocess, sys
p = json.loads(PAYLOAD)
state = pathlib.Path('/var/lib/gpu-jobd')
state.mkdir(mode=0o700, exist_ok=True)
backup = state / 'backups' / datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
backup.mkdir(parents=True, exist_ok=True)
files = {
    pathlib.Path('/usr/local/bin/gpu-jobd'): (p['source'], 0o755),
    pathlib.Path('/etc/systemd/system/gpu-jobd.service'): (p['unit'], 0o644),
}
for path, (content, mode) in files.items():
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, backup / path.name)
    stage = path.with_name('.' + path.name + '.new')
    stage.write_text(content)
    stage.chmod(mode)
    os.replace(stage, path)
config = pathlib.Path('/etc/gpu-jobd.json')
if not config.exists():
    config.write_text(json.dumps({
        'broker_url': 'http://192.168.0.2:8000',
        'bind': '192.168.0.3',
        'port': 8996,
        'python_allowlist': [
            r'H:\ExLlamaV3\venv\Scripts\python.exe',
            r'H:\llm\tabbyAPI\venv\Scripts\python.exe',
        ],
    }, indent=2) + '\n')
    config.chmod(0o600)
subprocess.run(['python3', '-m', 'py_compile', '/usr/local/bin/gpu-jobd'], check=True)
subprocess.run(['systemctl', 'daemon-reload'], check=True)
subprocess.run(['systemctl', 'enable', 'gpu-jobd.service'], check=True)
if not p['no_start']:
    subprocess.run(['systemctl', 'restart', 'gpu-jobd.service'], check=True)
print(json.dumps({'installed': True, 'backup': str(backup), 'started': not p['no_start'],
                  'config': str(config), 'state': str(state)}))
'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-start', action='store_true', help='install and enable without starting')
    args = parser.parse_args()
    py_compile.compile(str(SOURCE), doraise=True)
    payload = {'source': SOURCE.read_text(), 'unit': UNIT.read_text(), 'no_start': args.no_start}
    remote = REMOTE.replace('json.loads(PAYLOAD)', 'json.loads(' + repr(json.dumps(payload)) + ')')
    subprocess.run(['ssh', '-o', 'BatchMode=yes', 'root@192.168.0.3', 'python3', '-'],
                   input=remote, text=True, check=True)


if __name__ == '__main__':
    main()
