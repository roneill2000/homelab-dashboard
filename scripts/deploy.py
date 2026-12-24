"""Deploy via Proxmox SSH. Existing credentials never leave LXC 104."""
from pathlib import Path
import json
import re
import subprocess

ROOT = Path(__file__).resolve().parent.parent  # repo root (this script lives in scripts/)
BACKEND = ROOT / 'backend'

# The modules homelab-gpu-broker.service loads (systemd/homelab-gpu-broker.service). A deploy that
# changes none of them must not restart the broker: the restart kills every active pi/Pocket/Open WebUI
# stream and resets the GPU session queue (zero-disruption deploys, SPEC 2026-11-19 Part A).
# The broker runs ai_monitor's collector loop, and that loop imports engine_metrics, so it is a broker module too.
BROKER_MODULES = ('gpu_broker.py', 'ai_monitor.py', 'ai_history.py', 'pc_net.py', 'engine_metrics.py')


def needs_broker_restart(before_hashes, after_hashes):
    """Pure change-detection for the broker restart: True when any broker module's staged hash differs from
    the on-disk hash, or the file did not exist yet. Keys are module names (BROKER_MODULES); None means absent."""
    for name, staged in after_hashes.items():
        if before_hashes.get(name) != staged:
            return True
    return False


# The repo SHA of the last successful deploy, recorded on Proxmox where the fleet probe reads it
# (updates/homelab_update.py staged_status -> fleet['staged'] -> the "N staged · not deployed" pill
# and the morning digest line).
DEPLOYED_SHA_REMOTE = '/var/lib/homelab-dashboard/deployed-sha'


def head_sha(root=ROOT):
    """The repo commit whose files this deploy installs, or None when root is not a git checkout."""
    try:
        r = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=10)
        sha = r.stdout.strip().lower()
        return sha if r.returncode == 0 and re.fullmatch(r'[0-9a-f]{40}', sha) else None
    except Exception:
        return None


def tree_dirty(root=ROOT):
    """True when the checkout has uncommitted changes: the deploy installs files that do not match
    HEAD, so the staged count would understate reality and Ryan must see a warning."""
    try:
        r = subprocess.run(['git', '-C', str(root), 'status', '--porcelain'], capture_output=True, text=True, timeout=10)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def record_deployed_sha(sha, run=subprocess.run):
    """Write the deployed SHA on Proxmox (written whole with printf, then moved into place). Returns
    False on failure; the caller warns rather than failing an otherwise healthy deploy. The remote
    command is ONE ssh argument: ssh joins argv before the remote shell parses it, so
    ['sh', '-c', cmd] arrives as `sh -c mkdir -p ... && ...` and the && chain runs in the login
    shell with a bare operand-less mkdir (that broke the 10 Dec deploy at 04:54)."""
    cmd = (f"mkdir -p /var/lib/homelab-dashboard && printf '{sha}\\n' > {DEPLOYED_SHA_REMOTE}.new "
           f"&& chmod 644 {DEPLOYED_SHA_REMOTE}.new && mv {DEPLOYED_SHA_REMOTE}.new {DEPLOYED_SHA_REMOTE}")
    try:
        r = run(['ssh', '-o', 'BatchMode=yes', 'root@192.168.0.3', cmd], capture_output=True, text=True)
        return getattr(r, 'returncode', 1) == 0
    except Exception:
        return False

REMOTE = r"""
import ast, base64, datetime, hashlib, json, os, pathlib, re, shutil, subprocess, time, urllib.request
payload = json.loads(PAYLOAD)
backend = pathlib.Path('/usr/local/bin/homelab-dashboard.py')
source = backend.read_text(encoding='utf-8')
original_sha = hashlib.sha256(source.encode()).hexdigest()
node = next(n for n in ast.parse(source).body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'INDEX_HTML' for t in n.targets))
lines = source.splitlines(keepends=True)
lines[node.lineno-1:node.end_lineno] = ["INDEX_HTML = open('/opt/homelab-dashboard/index.html', encoding='utf-8').read()\n"]
updated = ''.join(lines)
patch_namespace = {}
exec(compile(payload['backend_patch.py'], 'backend_patch.py', 'exec'), patch_namespace)
updated = patch_namespace['patch_backend'](updated)
updated = patch_namespace['patch_glances_v5'](updated)
updated = patch_namespace['patch_unraid_uptime'](updated)
updated = patch_namespace['patch_log_details'](updated)
updated = patch_namespace['patch_log_groups'](updated)
updated = patch_namespace['patch_qwen'](updated)
updated = patch_namespace['patch_memos'](updated)
updated = patch_namespace['patch_actions'](updated)
marker = '# HOMELAB_STORAGE_V2'
if marker not in updated:
    updated = updated.replace('class DashboardHandler(', 'import storage_monitor\nstorage_monitor.start()\n\n'+marker+'\nclass DashboardHandler(', 1)
    route = '''        import urllib.parse
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/storage":
            try:
                window = int(urllib.parse.parse_qs(parsed.query).get("window", ["3600"])[0])
            except ValueError:
                self.send_error(400, "Invalid history window")
                return
            try:
                body = json.dumps(storage_monitor.snapshot(window)).encode("utf-8")
            except Exception:
                self.send_error(503, "Storage history unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
'''
    assert '    def do_GET(self):\n' in updated
    updated = updated.replace('    def do_GET(self):\n', '    def do_GET(self):\n'+route, 1)
updated = patch_namespace['patch_nightly_fine'](updated)
updated = patch_namespace['patch_action_hardening'](updated)
updated = patch_namespace['patch_updates'](updated)
updated = patch_namespace['patch_jellyfin_auth'](updated)
updated = patch_namespace['patch_opencode'](updated)
updated = patch_namespace['patch_speedtest_latest_completed'](updated)
updated = patch_namespace['patch_speedtest_time'](updated)
updated = patch_namespace['patch_remove_kasm'](updated)
updated = patch_namespace['patch_pihole_vip'](updated)
updated = patch_namespace['patch_m3_brand'](updated)
updated = patch_namespace['patch_compression'](updated)
updated = patch_namespace['patch_fonts'](updated)
updated = patch_namespace['patch_static_assets'](updated)
updated = patch_namespace['patch_inline_safe'](updated)
updated = patch_namespace['patch_hardening'](updated)
updated = patch_namespace['patch_widget'](updated)
updated = patch_namespace['patch_ai_live'](updated)
updated = patch_namespace['patch_ai_queue'](updated)
updated = patch_namespace['patch_ai_monitor'](updated)
updated = patch_namespace['patch_storage_fast'](updated)
updated = patch_namespace['patch_now_playing'](updated)
updated = patch_namespace['patch_widget_cloud'](updated)
updated = patch_namespace['patch_widget_dns'](updated)
updated = patch_namespace['patch_widget_basalt'](updated)
updated = patch_namespace['patch_widget_basalt_flash'](updated)
updated = patch_namespace['patch_widget_minecraft_stopped'](updated)
updated = patch_namespace['patch_widget_more'](updated)
updated = patch_namespace['patch_widget_model_label'](updated)
updated = patch_namespace['patch_wireguard_lxc117'](updated)
updated = patch_namespace['patch_pi_webui'](updated)
updated = patch_namespace['patch_nexterm'](updated)
updated = patch_namespace['patch_frigate'](updated)
updated = patch_namespace['patch_network_map_rows'](updated)
updated = patch_namespace['patch_gaming_pc_probe'](updated)
updated = patch_namespace['patch_caddy_vip'](updated)
updated = patch_namespace['patch_opi_services'](updated)
updated = patch_namespace['patch_search_router'](updated)
updated = patch_namespace['patch_search_router_stats'](updated)
updated = patch_namespace['patch_search_router_capped'](updated)
updated = patch_namespace['patch_search_router_actions'](updated)
updated = patch_namespace['patch_gzip_json'](updated)
updated = patch_namespace['patch_storage_sections'](updated)
updated = patch_namespace['patch_audit_fixes'](updated)
updated = patch_namespace['patch_http_hygiene'](updated)
updated = patch_namespace['patch_iptv'](updated)
compile(updated, str(backend), 'exec')
compile(payload['storage_monitor.py'], 'storage_monitor.py', 'exec')
compile(payload['activity_monitor.py'], 'activity_monitor.py', 'exec')
compile(payload['log_monitor.py'], 'log_monitor.py', 'exec')
compile(payload['qwen_proxy.py'], 'qwen_proxy.py', 'exec')
compile(payload['update_proxy.py'], 'update_proxy.py', 'exec')
compile(payload['gpu_monitor.py'], 'gpu_monitor.py', 'exec')
compile(payload['pc_net.py'], 'pc_net.py', 'exec')
compile(payload['energy_monitor.py'], 'energy_monitor.py', 'exec')
compile(payload['maintenance.py'], 'maintenance.py', 'exec')
compile(payload['ai_history.py'], 'ai_history.py', 'exec')
compile(payload['ai_telemetry.py'], 'ai_telemetry.py', 'exec')
compile(payload['net_monitor.py'], 'net_monitor.py', 'exec')
compile(payload['ai_monitor.py'], 'ai_monitor.py', 'exec')
compile(payload['engine_metrics.py'], 'engine_metrics.py', 'exec')
compile(payload['gpu_broker.py'], 'gpu_broker.py', 'exec')
compile(payload['download_proxy.py'], 'download_proxy.py', 'exec')
compile(payload['iptv_monitor.py'], 'iptv_monitor.py', 'exec')
assert '/*__INITIAL_TELEMETRY_SLOT__*/' in payload['index.html']
backup = pathlib.Path('/opt/homelab-dashboard/backups') / datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
backup.mkdir(parents=True, mode=0o700)
os.chmod(backup.parent, 0o700)
targets = {'/usr/local/bin/ai_monitor.py': payload['ai_monitor.py'], '/usr/local/bin/gpu_broker.py': payload['gpu_broker.py'], '/usr/local/bin/download_proxy.py': payload['download_proxy.py'], '/usr/local/bin/iptv_monitor.py': payload['iptv_monitor.py'], '/usr/local/bin/gpu_monitor.py': payload['gpu_monitor.py'], '/usr/local/bin/pc_net.py': payload['pc_net.py'], '/usr/local/bin/energy_monitor.py': payload['energy_monitor.py'], '/usr/local/bin/maintenance.py': payload['maintenance.py'], '/usr/local/bin/ai_history.py': payload['ai_history.py'], '/usr/local/bin/ai_telemetry.py': payload['ai_telemetry.py'], '/usr/local/bin/engine_metrics.py': payload['engine_metrics.py'], '/usr/local/bin/net_monitor.py': payload['net_monitor.py'], '/usr/local/bin/qwen_proxy.py': payload['qwen_proxy.py'], '/usr/local/bin/update_proxy.py': payload['update_proxy.py'], '/usr/local/bin/log_monitor.py': payload['log_monitor.py'], '/usr/local/bin/activity_monitor.py': payload['activity_monitor.py'], str(backend): updated, '/usr/local/bin/storage_monitor.py': payload['storage_monitor.py'], '/opt/homelab-dashboard/index.html': payload['index.html'], '/opt/homelab-dashboard/catalog.json': payload['catalog.json'], '/opt/homelab-dashboard/model-names.json': payload['model-names.json']}
fonts_dir = pathlib.Path('/opt/homelab-dashboard/fonts')
fonts_dir.mkdir(parents=True, exist_ok=True)
for fname, b64 in payload.get('fonts', {}).items():
    fp = fonts_dir / fname
    fp.write_bytes(base64.b64decode(b64))
    os.chmod(fp, 0o644)
manifest = {}
for target, content in targets.items():
    p = pathlib.Path(target)
    manifest[target] = p.exists()
    if p.exists(): shutil.copy2(p, backup / p.name)
    stage = p.with_name(p.name+'.new')
    stage.write_text(content)
    os.chmod(stage, p.stat().st_mode & 0o777 if p.exists() else 0o644)
(backup/'manifest.json').write_text(json.dumps(manifest))
if hashlib.sha256(backend.read_bytes()).hexdigest() != original_sha:
    raise RuntimeError('Backend changed during staging; no files installed')
# Broker restart decision (SPEC 2026-11-19 Part A): only restart homelab-gpu-broker when one of the modules
# it loads changed or is new; a CSS/JS/dashboard-only deploy must not kill active model sessions.
broker_targets = {'gpu_broker.py': '/usr/local/bin/gpu_broker.py', 'ai_monitor.py': '/usr/local/bin/ai_monitor.py', 'ai_history.py': '/usr/local/bin/ai_history.py', 'pc_net.py': '/usr/local/bin/pc_net.py', 'engine_metrics.py': '/usr/local/bin/engine_metrics.py'}
def _disk_sha(path):
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except OSError:
        return None
before_hashes = {name: _disk_sha(target) for name, target in broker_targets.items()}
after_hashes = {name: hashlib.sha256(payload[name].encode('utf-8')).hexdigest() for name in broker_targets}
broker_restart = any(before_hashes.get(name) != digest for name, digest in after_hashes.items())
static_dir = pathlib.Path('/opt/homelab-dashboard/static')
static_dir.mkdir(parents=True, exist_ok=True)
keep = set()
for name, content in payload.get('static_assets', {}).items():
    if not re.fullmatch(r'app\.[a-f0-9]{12}\.(js|css)', name):
        continue
    keep.add(name)
    fp = static_dir / name
    fp.write_text(content)
    os.chmod(fp, 0o644)
try:
    for target in targets:
        p = pathlib.Path(target)
        os.replace(p.with_name(p.name+'.new'), p)
    subprocess.run(['systemctl','restart','homelab-dashboard'], check=True)
    # The GPU broker (systemd/homelab-gpu-broker.service) shares ai_monitor; restart it only where it is installed
    # AND only when one of its modules changed (see broker_restart above).
    if broker_restart:
        subprocess.run(['systemctl','try-restart','homelab-gpu-broker'], check=False)
    for attempt in range(25):
        try:
            with urllib.request.urlopen('http://127.0.0.1/api/storage', timeout=2) as response:
                data = json.load(response)
            assert len(data['disks']) == 4
            break
        except Exception:
            if attempt == 24: raise
            time.sleep(1)
    # The page itself must load: GET / and every static file it needs answer 200 (19 Nov: /static/react.js 500'd
    # on every request while /api/storage was fine, and this gate passed a dashboard that could not render).
    with urllib.request.urlopen('http://127.0.0.1/', timeout=5) as response:
        page = response.read().decode('utf-8', 'replace')
    for name in keep:
        assert '/static/' + name in page, 'index.html does not reference ' + name
    for path in ['/static/react.js', '/static/react-dom.js'] + ['/static/' + name for name in sorted(keep)]:
        with urllib.request.urlopen('http://127.0.0.1' + path, timeout=5) as response:
            assert response.status == 200 and response.read(1), path
    # Stale hashed bundles go only after the new ones are in place and the service is healthy (Part B).
    for old in static_dir.glob('app.*'):
        if old.name not in keep:
            old.unlink()
except Exception:
    for target, existed in manifest.items():
        if existed: shutil.copy2(backup/pathlib.Path(target).name, target)
        else: pathlib.Path(target).unlink(missing_ok=True)
    subprocess.run(['systemctl','restart','homelab-dashboard'], check=True)
    raise RuntimeError('Deployment failed; previous files restored') from None
print(json.dumps({'backup':str(backup),'status':'healthy','broker_restarted':broker_restart,'backend_sha256':hashlib.sha256(backend.read_bytes()).hexdigest()}))
"""


def push_to_n100():
    """The n100 download worker's own files, so its rules cannot drift from this repo.

    Each file is staged on .3, checked there (python or bash), then installed. A file that does not
    pass on .3 stops the deploy instead of half-updating the download worker.
    """
    jobs = [('homelab_download_lib.py', '/usr/local/sbin/homelab_download_lib.py', 'python3 -m py_compile'),
            ('homelab_download_rpc.py', '/usr/local/sbin/homelab-download-rpc', 'python3 -m py_compile'),
            ('homelab-download', '/usr/local/bin/homelab-download', 'bash -n')]
    for name, target, check in jobs:
        staged = '/var/tmp/deploy-' + name
        cmd = f'cat > {staged} && {check} {staged} && install -m 0755 {staged} {target} && rm -f {staged}'
        proc = subprocess.run(['ssh', '-o', 'BatchMode=yes', 'root@192.168.0.3', 'sh', '-c', cmd],
                              input=(ROOT / 'scripts' / name).read_text(encoding='utf-8'),
                              capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit('n100 download worker not updated: %s did not pass %s on .3\n%s'
                             % (name, check, (proc.stderr or proc.stdout).strip()[:400]))
    subprocess.run(['ssh', '-o', 'BatchMode=yes', 'root@192.168.0.3', 'mkdir', '-p', '/var/lib/homelab-download/jobs'],
                   check=True)
    print('n100 download worker updated')


if __name__ == '__main__':
    import base64
    fonts_payload = {
        p.name: base64.b64encode(p.read_bytes()).decode('ascii')
        for p in (ROOT / 'fonts').glob('*.woff2')
    }
    data = {name:((BACKEND if name.endswith('.py') else ROOT)/name).read_text(encoding='utf-8') for name in ('index.html','catalog.json','model-names.json','storage_monitor.py','activity_monitor.py','log_monitor.py','backend_patch.py','qwen_proxy.py','update_proxy.py','pc_net.py','gpu_monitor.py','energy_monitor.py','maintenance.py','ai_history.py','net_monitor.py','ai_monitor.py','ai_telemetry.py','gpu_broker.py','download_proxy.py','engine_metrics.py','iptv_monitor.py')}
    data['fonts'] = fonts_payload
    static_payload = {}
    static_folder = ROOT / 'static'
    if static_folder.is_dir():
        for p in static_folder.glob('app.*'):
            if re.fullmatch(r'app\.[a-f0-9]{12}\.(js|css)', p.name):
                static_payload[p.name] = p.read_text(encoding='utf-8')
    data['static_assets'] = static_payload
    script = REMOTE.replace('json.loads(PAYLOAD)', 'json.loads('+repr(json.dumps(data))+')')
    subprocess.run(['ssh','-o','BatchMode=yes','root@192.168.0.3','pct','exec','104','--','python3','-'], input=script, text=True, check=True)
    push_to_n100()
    sha = head_sha()
    if sha is None:
        print('WARNING: not a git checkout; deployed SHA not recorded')
    else:
        if tree_dirty():
            print(f'WARNING: working tree has uncommitted changes; live code may differ from {sha[:12]}')
        print('deployed-sha recorded: ' + sha[:12] if record_deployed_sha(sha)
              else 'WARNING: deployed SHA could not be written to ' + DEPLOYED_SHA_REMOTE)
