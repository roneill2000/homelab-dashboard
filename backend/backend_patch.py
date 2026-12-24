"""Pure, bounded backend accuracy migration; credentials stay in remote memory."""
import ast

MARKER = '# HOMELAB_ACCURACY_V1'
HELPERS = '''
def _dashboard_number(value, digits=0):
    import math
    try:
        number = float(value) if value is not None else None
        return round(number, digits) if number is not None and math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None

def _dashboard_observed(path, payload=None, online=True):
    keys = path.split('.')
    previous = TELEMETRY
    for key in keys:
        previous = previous.get(key, {})
    if not isinstance(previous, dict):
        previous = {}
    result = dict(previous if payload is None else payload)
    stamp = int(time.time())
    result.update(online=bool(online), last_attempt_at=stamp,
                  last_success_at=stamp if online else previous.get('last_success_at'),
                  error=None if online else 'Source poll failed')
    return result

def _dashboard_dns_cluster():
    with STATE_LOCK:
        dns = TELEMETRY['pihole']
        nodes = [dns.get('primary', {}), dns.get('secondary', {})]
        available = all(n.get('online') is True for n in nodes)
        flags = [n.get('blocking') for n in nodes]
        blocking = True if available and all(v is True for v in flags) else False if available and all(v is False for v in flags) else None
        status = 'protected' if blocking is True else 'paused' if blocking is False else 'mixed' if available else 'unknown'
        dns.update(blocking=blocking, status=status)
        TELEMETRY['pihole'] = _dashboard_observed('pihole', dns, available)
'''


def telemetry_path(node):
    keys = []
    while isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        keys.insert(0, node.slice.value)
        node = node.value
    return keys if isinstance(node, ast.Name) and node.id == 'TELEMETRY' else None


def expression(text):
    return ast.parse(text, mode='eval').body


class CollectorPatch(ast.NodeTransformer):
    def __init__(self, function_name):
        self.function_name = function_name

    def visit_Call(self, node):
        self.generic_visit(node)
        if self.function_name == 'poll_dns_and_speed' and isinstance(node.func, ast.Attribute) and node.func.attr == 'get' and len(node.args) == 2:
            if isinstance(node.args[0], ast.Constant) and node.args[0].value == '_blocking':
                node.args[1] = ast.Constant(None)
            elif isinstance(node.args[1], ast.Constant) and node.args[1].value in (2195333, 18):
                node.args[1] = ast.Constant(None)
        return node

    def visit_Subscript(self, node):
        self.generic_visit(node)
        if self.function_name == 'poll_media_and_syslog' and telemetry_path(node) == ['media', 'radarr']:
            node.slice = ast.Constant('readarr')
        return node

    def visit_Dict(self, node):
        self.generic_visit(node)
        if self.function_name == 'poll_unraid_and_scrutiny':
            for i, key in enumerate(node.keys):
                if isinstance(key, ast.Constant) and key.value == 'healthy':
                    value = node.values[i]
                    if isinstance(value, ast.Compare) and isinstance(value.left, ast.Call):
                        reading = value.left
                        reading.args = reading.args[:1]
                        node.values[i] = ast.IfExp(test=ast.Compare(left=reading, ops=[ast.IsNot()], comparators=[ast.Constant(None)]), body=value, orelse=ast.Constant(None))
        return node

    def visit_Assign(self, node):
        self.generic_visit(node)
        if len(node.targets) != 1:
            return node
        target = node.targets[0]
        name = target.id if isinstance(target, ast.Name) else None
        sensors = {'cpu_temp', 'nvme_temp', 'gpu_temp', 'gpu_fan_rpm'}
        scratch = {'scratch_pct', 'scratch_free_gb', 'scratch_total_gb'}
        if self.function_name in {'poll_proxmox', 'poll_unraid_and_scrutiny'}:
            if name in sensors:
                if isinstance(node.value, ast.Constant):
                    node.value = ast.Constant(None)
                else:
                    # Existing assignments are round(float(sensor.get('value', fallback))).
                    gets = [n for n in ast.walk(node.value) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'get']
                    if len(gets) != 1:
                        raise ValueError('Unexpected sensor expression')
                    reading = gets[0]
                    reading.args = reading.args[:1]
                    node.value = ast.Call(func=ast.Name('_dashboard_number', ast.Load()), args=[reading], keywords=[])
            elif name in scratch and isinstance(node.value, ast.Constant):
                node.value = ast.Constant(None)
        path = telemetry_path(target)
        if not path:
            return node
        if path[-1] == 'online' and isinstance(node.value, ast.Constant) and node.value.value is False:
            parent = target.value
            return ast.copy_location(ast.Assign(targets=[parent], value=ast.Call(func=ast.Name('_dashboard_observed', ast.Load()), args=[ast.Constant('.'.join(path[:-1]))], keywords=[ast.keyword(arg='online', value=ast.Constant(False))])), node)
        eligible = {'pve', 'unraid', 'scrutiny', 'speedtest', 'syslog', 'netalertx', 'services', 'weather'}
        watched = len(path) == 1 and path[0] in eligible or len(path) == 2 and path[0] == 'media' or path in [['pihole', 'primary'], ['pihole', 'secondary']]
        if watched:
            if path == ['media', 'readarr'] and isinstance(node.value, ast.Dict):
                node.value.keys = [ast.Constant('books') if isinstance(k, ast.Constant) and k.value == 'movies' else k for k in node.value.keys]
            node.value = ast.Call(func=ast.Name('_dashboard_observed', ast.Load()), args=[ast.Constant('.'.join(path)), node.value], keywords=[])
        return node


def patch_backend(source):
    """Return patched source without executing it, logging it, or writing it."""
    if MARKER in source:
        compile(source, '<dashboard>', 'exec')
        return source
    tree = ast.parse(source)
    names = {'poll_proxmox', 'poll_unraid_and_scrutiny', 'poll_dns_and_speed', 'poll_media_and_syslog', 'poll_network_and_matrix'}
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    missing = names - functions.keys()
    if missing:
        raise ValueError('Unsupported backend: collector functions missing')
    edits = []
    for name in names:
        old = functions[name]
        start, end = old.lineno, old.end_lineno
        node = CollectorPatch(name).visit(old)
        if name == 'poll_dns_and_speed':
            node.body.append(ast.Expr(value=ast.Call(func=ast.Name('_dashboard_dns_cluster', ast.Load()), args=[], keywords=[])))
        ast.fix_missing_locations(node)
        edits.append((start, end, ast.unparse(node) + '\n'))
    # The legacy Readarr collector mislabeled its result as Radarr. Remove only
    # that initializer entry; this does not discover or invent a Radarr service.
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'TELEMETRY' for t in node.targets) and isinstance(node.value, ast.Dict):
            changed = False
            for key, value in zip(node.value.keys, node.value.values):
                if isinstance(key, ast.Constant) and key.value == 'media' and isinstance(value, ast.Dict):
                    for i, media_key in enumerate(value.keys):
                        if isinstance(media_key, ast.Constant) and media_key.value == 'radarr':
                            value.keys[i] = ast.Constant('readarr')
                            value.values[i] = expression("{'online': False, 'books': None, 'queue': None}")
                            changed = True
            if changed:
                ast.fix_missing_locations(node)
                edits.append((node.lineno, node.end_lineno, ast.unparse(node) + '\n'))
    lines = source.splitlines(keepends=True)
    for start, end, replacement in sorted(edits, reverse=True):
        lines[start-1:end] = [replacement]
    # Helpers precede all function definitions and any service start calls.
    result = ''.join(lines)
    insertion = next(n.lineno for n in ast.parse(result).body if isinstance(n, ast.FunctionDef))
    lines = result.splitlines(keepends=True)
    lines[insertion-1:insertion-1] = [MARKER + '\n' + HELPERS + '\n']
    result = ''.join(lines)
    compile(result, '<dashboard>', 'exec')
    return result

LOG_MARKER = '# HOMELAB_FULL_LOG_V1'
LOG_HELPER = '''
def _dashboard_log_details(status):
    import json, math, urllib.request
    result = dict(status, latest_event=None, last_alert_full=False)
    try:
        with urllib.request.urlopen('http://192.168.0.3:8999/api/alerts', timeout=3) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            return result
        events = json.loads(raw)
        if not isinstance(events, list):
            return result
        candidates = [e for e in events[:100] if isinstance(e, dict) and isinstance(e.get('msg'), str)
                      and isinstance(e.get('ts'), (int, float)) and math.isfinite(e['ts'])]
        if candidates:
            event = max(candidates, key=lambda e: e['ts'])
            result.update(last_alert=event['msg'], last_alert_full=True,
                          latest_event={k:event.get(k) for k in ('msg','host','level','ts')})
    except Exception:
        pass
    return result
'''


def patch_log_details(source):
    """Fetch the bounded full-entry endpoint before acquiring the state lock."""
    if LOG_MARKER in source:
        return source
    tree = ast.parse(source)
    edits = []
    class LogPatch(ast.NodeTransformer):
        matched = 0
        def visit_Assign(self, node):
            self.generic_visit(node)
            value = node.value
            if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == 'fetch_json'
                    and value.args and isinstance(value.args[0], ast.Constant)
                    and value.args[0].value == 'http://192.168.0.3:8999/api/status'
                    and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
                self.matched += 1
                name = node.targets[0].id
                return [node, ast.Assign(targets=[ast.Name(name, ast.Store())], value=expression('_dashboard_log_details('+name+')'))]
            return node
        def visit_Dict(self, node):
            self.generic_visit(node)
            for k,v in zip(node.keys,node.values):
                if isinstance(k,ast.Constant) and k.value=='last_alert' and isinstance(v,ast.Call) and isinstance(v.func,ast.Attribute):
                    base=ast.unparse(v.func.value)
                    node.keys += [ast.Constant('latest_event'),ast.Constant('last_alert_full')]
                    node.values += [expression(base+".get('latest_event')"),expression(base+".get('last_alert_full', False)")]
                    break
            return node
    for old in tree.body:
        if isinstance(old,ast.FunctionDef) and old.name in ('poll_media_and_syslog','task_syslog'):
            transformer=LogPatch();new=transformer.visit(old)
            if transformer.matched:
                ast.fix_missing_locations(new)
                edits.append((old.lineno,old.end_lineno,ast.unparse(new)+'\n'))
    if not edits:
        raise ValueError('Expected syslog collector not found')
    lines=source.splitlines(keepends=True)
    for start,end,replacement in sorted(edits,reverse=True): lines[start-1:end]=[replacement]
    result=''.join(lines)
    insertion=next(n.lineno for n in ast.parse(result).body if isinstance(n,ast.FunctionDef))
    lines=result.splitlines(keepends=True);lines[insertion-1:insertion-1]=[LOG_MARKER+'\n'+LOG_HELPER+'\n']
    result=''.join(lines);compile(result,'<dashboard>','exec')
    return result


def patch_log_groups(source):
    marker='# HOMELAB_LOG_GROUPS_V1'
    if marker in source:return source
    tree=ast.parse(source);edits=[]
    for old in tree.body:
        if isinstance(old,ast.FunctionDef) and old.name=='_dashboard_log_details':
            edits.append((old.lineno,old.end_lineno,'def _dashboard_log_details(status):\n    import log_monitor\n    return log_monitor.details(status)\n'))
        elif isinstance(old,ast.FunctionDef) and old.name in ('task_syslog','poll_media_and_syslog'):
            changed=False
            for node in ast.walk(old):
                if isinstance(node,ast.Dict):
                    for key,value in zip(node.keys,node.values):
                        if isinstance(key,ast.Constant) and key.value=='latest_event' and isinstance(value,ast.Call) and isinstance(value.func,ast.Attribute):
                            base=ast.unparse(value.func.value)
                            node.keys += [ast.Constant('log_groups'),ast.Constant('log_window')]
                            node.values += [expression(base+".get('log_groups')"),expression(base+".get('log_window')")]
                            changed=True;break
            if changed:
                ast.fix_missing_locations(old);edits.append((old.lineno,old.end_lineno,ast.unparse(old)+'\n'))
    if len(edits)<2:raise ValueError('Expected full log collector not found')
    lines=source.splitlines(keepends=True)
    for start,end,value in sorted(edits,reverse=True):lines[start-1:end]=[value]
    result=''.join(lines)+'\n'+marker+'\n';compile(result,'<dashboard>','exec');return result


def patch_qwen(source):
    marker='# HOMELAB_QWEN_V1'
    if marker in source:return source
    tree=ast.parse(source)
    handler=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='DashboardHandler')
    edits=[]
    for method in handler.body:
        if isinstance(method,ast.FunctionDef) and method.name in ('do_GET','do_POST'):
            post=method.name=='do_POST'
            edits.append((method.body[0].lineno-1,
                          '        import qwen_proxy\n        if qwen_proxy.handle(self, post='+str(post)+'): return\n'))
    if len(edits)!=2:raise ValueError('Expected GET and POST handlers')
    lines=source.splitlines(keepends=True)
    for index,code in sorted(edits,reverse=True):lines[index:index]=[code]
    result=''.join(lines)+'\n'+marker+'\n';compile(result,'<dashboard>','exec');return result


def patch_memos(source):
    """Add Memos to the existing bounded TCP monitor and host inventory."""
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix')
    found = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == 'port_targets':
                assert isinstance(node.value, ast.Dict)
                if 'memos' not in [getattr(k, 'value', None) for k in node.value.keys]:
                    node.value.keys.append(ast.Constant('memos'))
                    node.value.values.append(expression("('192.168.0.18', 5230)"))
                found.add(name)
            elif name == 'known':
                assert isinstance(node.value, ast.Dict)
                if 18 not in [getattr(k, 'value', None) for k in node.value.keys]:
                    node.value.keys.append(ast.Constant(18))
                    node.value.values.append(expression("('Memos', 'LXC 113', 'http://192.168.0.18:5230', checks.get('memos', False))"))
                found.add(name)
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
            if 18 not in [getattr(v, 'value', None) for v in node.iter.elts]:
                node.iter.elts.append(ast.Constant(18))
                node.iter.elts.sort(key=lambda v: v.value)
            found.add('matrix')
    assert found == {'port_targets', 'known', 'matrix'}, found
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn))+'\n']
    return ''.join(lines)


ACTION_GUARD = '''
def _dashboard_action_allowed(handler):
    import qwen_proxy
    try:
        length = int(handler.headers.get('Content-Length', '0'))
    except ValueError:
        length = -1
    if not qwen_proxy.same_origin(handler, 'X-Dashboard-Action'):
        code, message = 403, 'Use the homepage to run this action.'
    elif not 0 <= length <= 8192:
        code, message = 400, 'Invalid request body.'
    else:
        return True
    raw = json.dumps({'ok': False, 'error': message}).encode('utf-8')
    handler.send_response(code)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)
    return False

def _dashboard_timer(data):
    try:
        return max(1, min(3600, int(data.get('timer', 300))))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return 300
'''


def patch_actions(source):
    """Same-origin guard for action POSTs, bounded DNS pause, same-origin telemetry."""
    marker = '# HOMELAB_ACTION_GUARD_V1'
    if marker in source:
        return source
    replacements = [
        ('            self.send_header("Access-Control-Allow-Origin", "*")\n', ''),
        ('        if self.path == "/api/action/pihole-toggle":\n',
         '        if self.path.startswith("/api/action/") and not _dashboard_action_allowed(self): return\n'
         '        if self.path == "/api/action/pihole-toggle":\n'),
        ('            enable = bool(req_data.get("enable", True))\n',
         '            enable = bool(req_data.get("enable", True)) if isinstance(req_data, dict) else True\n'),
        ('            timer = int(req_data.get("timer", 300))\n',
         '            timer = _dashboard_timer(req_data)\n'),
        ('"timer": None if enable_bool else int(timer_sec)}',
         '"timer": None if enable_bool else _dashboard_timer({"timer": timer_sec})}'),
    ]
    for old, new in replacements:
        if source.count(old) != 1:
            raise ValueError('Expected action handler not found: ' + old.strip()[:60])
        source = source.replace(old, new)
    source = source.replace('class DashboardHandler(', ACTION_GUARD + '\n' + marker + '\nclass DashboardHandler(', 1)
    compile(source, '<dashboard>', 'exec')
    return source


def patch_action_hardening(source):
    """Spec 18 Nov 2026 (red team RT-24/RT-34): one body cap for every action POST, checked from
    Content-Length before the body is read or any action runs (qwen_proxy.check_action_body, called
    once at the top of do_POST), and a strictly typed pihole-toggle body (enable bool, timer int;
    unknown fields ignored, anything else 400). The loopback-Host-from-loopback rule lives in
    qwen_proxy.same_origin, which every action already calls. Applied after patch_actions (it
    rewrites the guard's length check) and after patch_nightly_fine (the cap line must sit ahead of
    every action route)."""
    marker = '# HOMELAB_ACTION_HARDEN_V1'
    if marker in source:
        return source
    # The per-request 8 KiB check moves to qwen_proxy.check_action_body (one cap for every
    # state-changing endpoint); the guard keeps the same-origin decision and its 403 reply.
    old_guard = ('def _dashboard_action_allowed(handler):\n'
                 '    import qwen_proxy\n'
                 '    try:\n'
                 '        length = int(handler.headers.get(\'Content-Length\', \'0\'))\n'
                 '    except ValueError:\n'
                 '        length = -1\n'
                 '    if not qwen_proxy.same_origin(handler, \'X-Dashboard-Action\'):\n'
                 '        code, message = 403, \'Use the homepage to run this action.\'\n'
                 '    elif not 0 <= length <= 8192:\n'
                 '        code, message = 400, \'Invalid request body.\'\n'
                 '    else:\n'
                 '        return True\n')
    new_guard = ('def _dashboard_action_allowed(handler):\n'
                 '    import qwen_proxy\n'
                 '    if not qwen_proxy.same_origin(handler, \'X-Dashboard-Action\'):\n'
                 '        code, message = 403, \'Use the homepage to run this action.\'\n'
                 '    else:\n'
                 '        return True\n')
    if source.count(old_guard) != 1:
        raise ValueError('Expected action guard not found')
    source = source.replace(old_guard, new_guard)
    # One body cap at the top of do_POST for the action paths: after the same-origin 403 (so a
    # refused request is still a 403), before any action route reads the body or acts.
    guard_line = '        if self.path.startswith("/api/action/") and not _dashboard_action_allowed(self): return\n'
    if source.count(guard_line) != 1:
        raise ValueError('Expected guarded action route in do_POST')
    source = source.replace(guard_line, guard_line +
                            '        import qwen_proxy\n        if self.path.startswith("/api/action/") and not qwen_proxy.check_action_body(self): return\n')
    # The pihole-toggle body: the handler reads only enable and timer, so validate both strictly
    # right after the parse; a junk body must be a 400, not a toggle with the defaults.
    pihole_anchor = ('            try:\n'
                     '                req_data = json.loads(raw)\n'
                     '            except Exception:\n'
                     '                req_data = {}\n'
                     '            enable = bool(req_data.get("enable", True)) if isinstance(req_data, dict) else True\n')
    if source.count(pihole_anchor) != 1:
        raise ValueError('Expected pihole-toggle route not found')
    source = source.replace(pihole_anchor, pihole_anchor.replace(
        '            except Exception:\n                req_data = {}\n',
        '            except Exception:\n                req_data = None\n'
    ).replace('            enable = ',
        '            if not qwen_proxy.pihole_toggle_body_ok(req_data):\n'
        '                raw = json.dumps({"ok": False, "error": "Invalid request body."}).encode("utf-8")\n'
        '                self.send_response(400)\n'
        '                self.send_header("Content-Type", "application/json")\n'
        '                self.send_header("Content-Length", str(len(raw)))\n'
        '                self.end_headers()\n'
        '                self.wfile.write(raw)\n'
        '                return\n'
        '            enable = '))
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


NIGHTLY_FINE_HELPERS = '''
def _nightly_fine_path():
    import os
    from pathlib import Path
    return Path(os.environ.get('HOMELAB_NIGHTLY_FINE_FILE', '/var/lib/homelab-dashboard/nightly-fine.json'))

def _nightly_fine_scrub(text):
    # Defence in depth, not the guarantee: the nightly runner redacts every reason with the same
    # scrub() the log reports use before it reaches the model (nightly/runner.py), and that copy is
    # installed next to the runner. This one is best effort because the dashboard host has no copy of
    # the redactor installed; when it is missing the text is still stored, unmarked, and never dropped.
    try:
        import homelab_log_snapshot
        if callable(getattr(homelab_log_snapshot, 'scrub', None)):
            return str(homelab_log_snapshot.scrub(str(text))), True
    except Exception:
        pass
    return str(text), False

def _nightly_fine_load():
    try:
        raw = _nightly_fine_path().read_text(encoding='utf-8')
    except FileNotFoundError:
        return []
    except Exception:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    items = data if isinstance(data, list) else (data.get('items') if isinstance(data, dict) else None)
    out = []
    for item in items or []:
        entry = _nightly_fine_valid(item)
        if entry is not None:
            out.append(entry)
    return out

def _nightly_fine_valid(item):
    # The stable key of a nightly log group is its id: sha256 over (host, level, normalized pattern),
    # written by the log snapshot. A mark is attached to that id, so it survives the raw example lines
    # changing, and neither the dashboard nor the UI has to re-implement the pattern normaliser.
    import re
    if not isinstance(item, dict):
        return None
    group_id = str(item.get('id') or '').strip().lower()
    if not re.fullmatch(r'[0-9a-f]{12}', group_id):
        return None
    host = str(item.get('host') or '').strip()
    level = str(item.get('level') or '').strip().upper()
    pattern = str(item.get('pattern') or item.get('normalized') or '').strip()
    if not host or len(host) > 64 or level not in ('CRITICAL', 'WARNING') or len(pattern) > 400:
        return None
    if not isinstance(item.get('marked_at'), (int, float)) or isinstance(item.get('marked_at'), bool):
        return None
    entry = {'id': group_id, 'host': host, 'level': level, 'pattern': pattern,
             'reason': str(item.get('reason') or '')[:200], 'marked_at': int(item['marked_at'])}
    if item.get('scrubbed'):
        entry['scrubbed'] = True
    return entry

def _nightly_fine_key(entry):
    return entry['id']

def _nightly_fine_save(items):
    import os
    path = _nightly_fine_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(items, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return items

def _nightly_fine_mark(group_id, host, level, pattern, reason, now=None):
    import time
    entry = _nightly_fine_valid({'id': group_id, 'host': host, 'level': level, 'pattern': pattern, 'marked_at': 1, 'reason': reason})
    if entry is None:
        return None
    text = str(reason or '').strip()
    if text:
        scrubbed, redacted = _nightly_fine_scrub(text)
        # Redaction first, then the cap: cutting first could slice a secret in half and re-form it.
        entry['reason'] = str(scrubbed)[:200]
        if redacted:
            entry['scrubbed'] = True
    entry['marked_at'] = int(time.time() if now is None else now)
    items = [item for item in _nightly_fine_load() if _nightly_fine_key(item) != _nightly_fine_key(entry)]
    items.append(entry)
    return _nightly_fine_save(items[-200:])

def _nightly_fine_remove(group_id, host, level, pattern):
    entry = _nightly_fine_valid({'id': group_id, 'host': host, 'level': level, 'pattern': pattern, 'marked_at': 1})
    if entry is None:
        return None
    items = _nightly_fine_load()
    keep = [item for item in items if _nightly_fine_key(item) != _nightly_fine_key(entry)]
    return _nightly_fine_save(keep), len(items) - len(keep)
'''


def patch_nightly_fine(source):
    """Ryan's "This is fine" feedback on nightly log review findings (SPEC-nightly-review-next item 5).

    GET /api/nightly-fine serves the stored list; POST /api/action/nightly-fine and
    /api/action/nightly-fine-remove add and clear one mark. A free-text reason is stored scrubbed and
    capped at 200 characters; scrubbed here when the log redactor is installed on this host, stored as typed
    otherwise. The nightly runner scrubs every reason again before the model sees it, which is the guarantee. A mark is never a suppression: the nightly review still reviews the group and tells
    the model what Ryan said. Both routes are read/write of one small local file; nothing is pushed to
    any service."""
    marker = '# HOMELAB_NIGHTLY_FINE_V1'
    if marker in source:
        return source
    post_anchor = '        if self.path.startswith("/api/action/") and not _dashboard_action_allowed(self): return\n'
    get_anchor = '        if parsed.path == "/api/storage":'
    if source.count(post_anchor) != 1:
        raise ValueError('Expected guarded action route in do_POST')
    if source.count(get_anchor) != 1:
        raise ValueError('Expected storage route in do_GET')
    source = source.replace(post_anchor, post_anchor + '''        if self.path.startswith("/api/action/nightly-fine"):
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                length = -1
            if length < 0 or length > 4096:  # a mark is a few hundred bytes; refuse anything odd before reading
                self.send_error(413 if length > 4096 else 400)
                return
            raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
            try:
                req_data = json.loads(raw)
            except Exception:
                req_data = {}
            payload = req_data if isinstance(req_data, dict) else {}
            if self.path == "/api/action/nightly-fine-remove":
                removed = _nightly_fine_remove(payload.get("id"), payload.get("host"), payload.get("level"), payload.get("pattern"))
                body = {"ok": removed is not None, "fine": _nightly_fine_load()}
            else:
                stored = _nightly_fine_mark(payload.get("id"), payload.get("host"), payload.get("level"), payload.get("pattern"), payload.get("reason"))
                body = {"ok": stored is not None, "fine": stored if stored is not None else _nightly_fine_load()}
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200 if body["ok"] else 400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
''', 1)
    source = source.replace(get_anchor, '''        if parsed.path == "/api/nightly-fine":
            self._dashboard_send(json.dumps({"fine": _nightly_fine_load()}).encode("utf-8"), "application/json", "no-store")
            return
''' + get_anchor, 1)
    source = source.replace('class DashboardHandler(', NIGHTLY_FINE_HELPERS + '\n' + marker + '\n\nclass DashboardHandler(', 1)
    compile(source, '<dashboard>', 'exec')
    return source


def patch_updates(source):
    """Route /api/updates to update_proxy ahead of every other handler."""
    marker = '# HOMELAB_UPDATES_V1'
    if marker in source:
        return source
    for method in ('GET', 'POST'):
        old = f'        import qwen_proxy\n        if qwen_proxy.handle(self, post={method == "POST"}): return\n'
        if source.count(old) != 1:
            raise ValueError('Expected Qwen route in do_' + method)
        source = source.replace(old, old + f'        import update_proxy\n        if update_proxy.handle(self, post={method == "POST"}): return\n')
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_jellyfin_auth(source):
    """Jellyfin 12 rejects the legacy X-Emby-Token header; send the token as an Authorization header instead.

    The token value stays where it already is on the server; only the header shape changes.
    """
    import re
    marker = '# HOMELAB_JELLYFIN_AUTH_V1'
    if marker in source:
        return source
    pattern = re.compile(r"\{'X-Emby-Token': '([0-9a-f]{32})'\}")
    if len(pattern.findall(source)) != 1:
        raise ValueError('Expected one Jellyfin token header')
    source = pattern.sub(lambda m: "{'Authorization': 'MediaBrowser Token=\"%s\"'}" % m.group(1), source)
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_opencode(source):
    """Retired agents' probes. OpenCode (:4096) was removed and OpenHands (LXC 114, :4097) retired on 2 Nov 2026; Hermes
    (LXC 116 WebUI :8787, row .21) was retired on 9 Nov 2026 for pi (patch_pi_webui adds pi's row, which renders on .21).
    Earlier deploys added them to the installed file, so their checks, rows and host-matrix entries are dropped here. Also
    adds the SearXNG probe. The name stays because deploy.py calls it."""
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix')
    found = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == 'port_targets':
                keys = [getattr(k, 'value', None) for k in node.value.keys]
                # Guacamole (LXC 111 Tomcat :8080) and UHF (:8080 on .13) were switched off 16 Nov 2026 (Nexterm replaces Guacamole).
                for gone in ('opencode', 'openhands', 'hermes', 'guacamole', 'uhf'):  # retired 2, 9 and 16 Nov 2026
                    keys = [getattr(k, 'value', None) for k in node.value.keys]
                    if gone in keys:
                        i = keys.index(gone)
                        del node.value.keys[i], node.value.values[i]
                # searxng: LXC 102 container behind search.lan (8 Nov 2026, Hermes added it to the installed file by hand).
                # audiobooks/rdt/flaresolverr/files (11 Nov 2026): they showed 'Unmonitored', so Audiobookshelf
                # crash-looping that day still read 'All clear'. Keys = catalog ids.
                for key, target in (('searxng', "('192.168.0.13', 8888)"), ('audiobooks', "('192.168.0.4', 13378)"),
                                    ('rdt', "('192.168.0.13', 6500)"), ('flaresolverr', "('192.168.0.13', 8191)"),
                                    ('files', "('192.168.0.13', 6501)")):
                    if key not in [getattr(k, 'value', None) for k in node.value.keys]:
                        node.value.keys.append(ast.Constant(key))
                        node.value.values.append(expression(target))
                # LXC 102 host check used Sonarr's :8989; Sonarr was removed 16 Nov 2026, so check Prowlarr's :9696.
                keys = [getattr(k, 'value', None) for k in node.value.keys]
                if 'utilities' in keys:
                    node.value.values[keys.index('utilities')] = expression("('192.168.0.13', 9696)")
                found.add(name)
            elif name == 'known':
                for gone in (19, 21):  # OpenHands .19, Hermes .21 (pi's row has its own key)
                    keys = [getattr(k, 'value', None) for k in node.value.keys]
                    if gone in keys:
                        i = keys.index(gone)
                        del node.value.keys[i], node.value.values[i]
                # 16 Nov 2026: .6 is Nexterm now (Guacamole off); .13's link pointed at Sonarr (removed).
                keys = [getattr(k, 'value', None) for k in node.value.keys]
                if 6 in keys:
                    node.value.values[keys.index(6)] = expression("('Nexterm', 'LXC 111', 'https://nexterm.lan', checks.get('nexterm', False))")
                if 13 in keys:
                    node.value.values[keys.index(13)] = expression("('Utilities Stack', 'LXC 102', 'http://192.168.0.13:9696', checks.get('utilities', False))")
                found.add(name)
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
            node.iter.elts = [v for v in node.iter.elts if getattr(v, 'value', None) not in (19, 21)]
            found.add('matrix')
    assert found == {'port_targets', 'known', 'matrix'}, found
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn))+'\n']
    return ''.join(lines)


def patch_pi_webui(source):
    """Add Pi Pocket, the pi coding agent web app (LXC 116, :8790, https://pi.lan,
    9 Nov 2026), to the TCP monitor, services list and host matrix, mirroring
    patch_opencode's Hermes/SearXNG rows. Replaces the removed third-party
    pi-web-ui (:8788); an old :8788 probe is rewritten in place. Token auth.
    Hermes (:8787, row .21) was retired 9 Nov 2026 (patch_opencode). Idempotent."""
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix')
    found = set()
    new_key = None
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == 'port_targets':
                keys = [getattr(k, 'value', None) for k in node.value.keys]
                if 'pi' not in keys:
                    node.value.keys.append(ast.Constant('pi'))
                    node.value.values.append(expression("('192.168.0.21', 8790)"))
                else:
                    node.value.values[keys.index('pi')] = expression("('192.168.0.21', 8790)")
                found.add(name)
            elif name == 'known':
                keys = [getattr(k, 'value', None) for k in node.value.keys]
                have_pi = any(
                    isinstance(v, ast.Tuple) and v.elts and getattr(v.elts[0], 'value', None) == 'pi'
                    for v in node.value.values)
                if not have_pi:
                    new_key = max((k for k in keys if isinstance(k, int)), default=0) + 1
                    node.value.keys.append(ast.Constant(new_key))
                    node.value.values.append(expression("('pi', 'LXC 116', 'https://pi.lan', checks.get('pi', False))"))
                else:
                    i = next(i for i, v in enumerate(node.value.values)
                             if isinstance(v, ast.Tuple) and getattr(v.elts[0], 'value', None) == 'pi')
                    node.value.values[i] = expression("('pi', 'LXC 116', 'https://pi.lan', checks.get('pi', False))")
                    new_key = getattr(node.value.keys[i], 'value', None)
                found.add(name)
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
            nums = [v.value for v in node.iter.elts if isinstance(v, ast.Constant)]
            if new_key is not None and new_key not in nums:
                node.iter.elts.append(ast.Constant(new_key))
                node.iter.elts.sort(key=lambda v: v.value if isinstance(v, ast.Constant) else 0)
            # pi (LXC 116, .21) keeps the row key it got next to Hermes' old .21 row; its key is not its address.
            for stmt in node.body:
                if (isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id == 'ip' and isinstance(stmt.value, ast.JoinedStr)):
                    if new_key is not None:
                        stmt.value = ast.IfExp(
                            test=ast.Compare(left=ast.Name(id='i'), ops=[ast.Eq()],
                                             comparators=[ast.Constant(new_key)]),
                            body=ast.Constant('192.168.0.21'), orelse=stmt.value)
                        stmt.value = ast.fix_missing_locations(stmt.value)
            # Label each row by its address, not its key: pi's key is not its octet.
            for sub in ast.walk(node):
                if isinstance(sub, ast.Dict):
                    for k_i, k in enumerate(sub.keys):
                        if getattr(k, 'value', None) == 'octet':
                            sub.values[k_i] = expression("f\".{ip.rsplit('.', 1)[1]}\"")
            found.add('matrix')
    assert found == {'port_targets', 'known', 'matrix'}, found
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn))+'\n']
    return ''.join(lines)


def patch_nexterm(source):
    """Add Nexterm (LXC 111, .6:6989, https://nexterm.lan, deployed 13 Nov 2026) to the TCP monitor so its
    tile shows Online/Unreachable. .6 already has the Guacamole host row, so no new matrix row is needed.
    Idempotent."""
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix'), None)
    if fn is None:
        raise ValueError('poll_network_and_matrix not found')
    target = None
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == 'port_targets':
                target = node
                break
    if target is None:
        raise ValueError('port_targets not found')
    keys = [getattr(k, 'value', None) for k in target.value.keys]
    if 'nexterm' not in keys:
        target.value.keys.append(ast.Constant('nexterm'))
        target.value.values.append(expression("('192.168.0.6', 6989)"))
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn))+'\n']
    return ''.join(lines)


def patch_frigate(source):
    """Add Frigate (Unraid .4:8971, https://frigate.lan, deployed 28 Nov 2026) to the TCP monitor so its
    tile shows Online/Unreachable. .4 already has the Unraid host row, so no new matrix row is needed.
    Idempotent."""
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix'), None)
    if fn is None:
        raise ValueError('poll_network_and_matrix not found')
    target = None
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == 'port_targets':
                target = node
                break
    if target is None:
        raise ValueError('port_targets not found')
    keys = [getattr(k, 'value', None) for k in target.value.keys]
    if 'frigate' not in keys:
        target.value.keys.append(ast.Constant('frigate'))
        target.value.values.append(expression("('192.168.0.4', 8971)"))
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn))+'\n']
    return ''.join(lines)


def patch_speedtest_latest_completed(source):
    """Show the newest *completed* Speedtest Tracker result; one failed run (e.g. Ookla NoServersException) used to blank the card."""
    import re
    marker = '# HOMELAB_SPEEDTEST_COMPLETED_V1'
    if marker in source:
        return source
    pattern = re.compile(r"st = fetch_json\('http://192\.168\.0\.14/api/v1/results/latest', headers=(\{[^}]*\})\)\.get\('data', \{\}\)")
    if len(pattern.findall(source)) != 1:
        raise ValueError('Expected one Speedtest Tracker fetch')
    source = pattern.sub(lambda m: "st = next((r for r in fetch_json('http://192.168.0.14/api/v1/results?page[size]=10&sort=-created_at', headers=" + m.group(1) + ").get('data', []) if r.get('status') == 'completed'), None)", source)  # None -> AttributeError -> card shows unavailable, never zeros
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_speedtest_time(source):
    """Expose when the shown Speedtest result ran, so an old result can't pass as current."""
    marker = '# HOMELAB_SPEEDTEST_TIME_V1'
    if marker in source:
        return source
    old = "'server': st.get('data', {}).get('server', {}).get('name', 'Comcast')}"
    if source.count(old) != 1:
        raise ValueError('Expected one Speedtest result dict')
    source = source.replace(old, "'server': st.get('data', {}).get('server', {}).get('name', 'Comcast'), 'tested_at': st.get('created_at')}")
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_remove_kasm(source):
    """Remove Kasm (LXC 103, 192.168.0.15) from port targets, known hosts, and IP matrix."""
    marker = '# HOMELAB_REMOVE_KASM_V1'
    if marker in source:
        return source
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix')
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == 'port_targets':
                pairs = [(k, v) for k, v in zip(node.value.keys, node.value.values) if getattr(k, 'value', None) != 'kasm']
                node.value.keys = [p[0] for p in pairs]
                node.value.values = [p[1] for p in pairs]
            elif name == 'known':
                pairs = [(k, v) for k, v in zip(node.value.keys, node.value.values) if getattr(k, 'value', None) != 15]
                node.value.keys = [p[0] for p in pairs]
                node.value.values = [p[1] for p in pairs]
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
            node.iter.elts = [elt for elt in node.iter.elts if getattr(elt, 'value', None) != 15]
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn))+'\n']
    source = ''.join(lines) + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_pihole_vip(source):
    """Expose Pi-hole VRRP floating VIP (192.168.0.8) in pihole telemetry, port_targets, and ip_matrix."""
    marker = '# HOMELAB_PIHOLE_VIP_V1'
    if marker in source:
        return source
    if "'vip': '192.168.0.8'" not in source:
        source = source.replace("'secondary': {'ip': '192.168.0.10'", "'vip': '192.168.0.8', 'secondary': {'ip': '192.168.0.10'", 1)
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix'), None)
    if fn is not None:
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name == 'port_targets' and isinstance(node.value, ast.Dict):
                    if not any(getattr(k, 'value', None) == 'pihole_vip' for k in node.value.keys):
                        node.value.keys.append(ast.Constant('pihole_vip'))
                        node.value.values.append(ast.parse("('192.168.0.8', 53)", mode='eval').body)
                elif name == 'known' and isinstance(node.value, ast.Dict):
                    if not any(getattr(k, 'value', None) == 8 for k in node.value.keys):
                        node.value.keys.append(ast.Constant(8))
                        node.value.values.append(ast.parse("('Pi-hole DNS VIP', 'VRRP Floating IP', 'http://192.168.0.11/admin', checks.get('pihole_vip', False))", mode='eval').body)
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
                vals = [getattr(e, 'value', None) for e in node.iter.elts]
                if 8 not in vals and 6 in vals:
                    idx = vals.index(6) + 1
                    node.iter.elts.insert(idx, ast.Constant(8))
        lines = source.splitlines(keepends=True)
        lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn)) + '\n']
        source = ''.join(lines)
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def _patch_port_targets(source, marker, targets):
    """Shared helper: add missing (name, (ip, port)) entries to port_targets inside
    poll_network_and_matrix. Returns (source, added_names). Idempotent per entry."""
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix'), None)
    if fn is None:
        raise ValueError('poll_network_and_matrix not found')
    found = False
    added = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == 'port_targets' and isinstance(node.value, ast.Dict):
                found = True
                existing = {getattr(k, 'value', None) for k in node.value.keys}
                for name, target in targets:
                    if name not in existing:
                        node.value.keys.append(ast.Constant(name))
                        node.value.values.append(expression(repr(target)))
                        added.append(name)
    if not found:
        raise ValueError('port_targets not found')
    if added:
        lines = source.splitlines(keepends=True)
        lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn)) + '\n']
        source = ''.join(lines)
    if marker not in source:
        source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source, added


def patch_caddy_vip(source):
    """The Caddy *.lan VIP (192.168.0.20) is a VRRP floating IP (CADDY_VIP id 20) between LXC 115
    (base IP 192.168.0.29, MASTER) and the Orange Pi (.10, BACKUP) since 8 Dec 2026. The matrix row
    for .20 was a hardcoded False, so telemetry reported the VIP offline; give it a real TCP probe
    on :443 and add the .29 primary-proxy row next to it."""
    marker = '# HOMELAB_CADDY_VIP_V1'
    if marker in source:
        return source
    source, _ = _patch_port_targets(source, '', [('caddy_vip', ('192.168.0.20', 443)), ('proxy115', ('192.168.0.29', 443))])
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix'), None)
    if fn is not None:
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name == 'known' and isinstance(node.value, ast.Dict):
                    keys = [getattr(k, 'value', None) for k in node.value.keys]
                    if 20 in keys:
                        idx = keys.index(20)
                        node.value.values[idx] = expression("('Caddy proxy VIP', 'VRRP Floating IP', 'https://proxy.lan', checks.get('caddy_vip', False))")
                    else:
                        node.value.keys.append(ast.Constant(20))
                        node.value.values.append(expression("('Caddy proxy VIP', 'VRRP Floating IP', 'https://proxy.lan', checks.get('caddy_vip', False))"))
                    if 29 not in keys:
                        node.value.keys.append(ast.Constant(29))
                        node.value.values.append(expression("('Caddy proxy (LXC 115)', 'Primary proxy', 'https://proxy.lan', checks.get('proxy115', False))"))
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
                vals = [getattr(e, 'value', None) for e in node.iter.elts]
                if 20 in vals and 29 not in vals:
                    node.iter.elts.insert(vals.index(20) + 1, ast.Constant(29))
        lines = source.splitlines(keepends=True)
        lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn)) + '\n']
        source = ''.join(lines)
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_opi_services(source):
    """SmokePing (smoke.lan, .10:8080) and the Lifeboat break-glass terminal (lifeboat.lan,
    .10:7681) get real TCP probes in port_targets so the services tile can see them."""
    marker = '# HOMELAB_OPI_SERVICES_V1'
    if marker in source:
        return source
    source, _ = _patch_port_targets(source, '', [('smokeping', ('192.168.0.10', 8080)), ('lifeboat', ('192.168.0.10', 7681))])
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


SEARCH_ROUTER_HELPER = '''
def _dashboard_search_router_sanitize(data):
    out = {'online': True}
    secret = ('key', 'token', 'secret', 'password', 'api')
    for period in ('today', 'month'):
        src = data.get(period)
        counters = {}
        if isinstance(src, dict):
            for key, value in src.items():
                if isinstance(key, str) and isinstance(value, (int, float)) and not isinstance(value, bool) \
                        and not any(word in key.lower() for word in secret):
                    counters[key[:32]] = value
        out[period] = counters
    providers = data.get('providers_configured')
    out['providers_configured'] = [p[:32] for p in providers[:8] if isinstance(p, str)] if isinstance(providers, list) else []
    breakers = data.get('tripped_breakers')
    tripped = []
    if isinstance(breakers, list):
        for item in breakers[:8]:
            if isinstance(item, dict):
                tripped.append({'provider': str(item.get('provider', ''))[:32], 'until': str(item.get('until', ''))[:40], 'reason': str(item.get('reason', ''))[:120]})
    out['tripped_breakers'] = tripped
    entries = data.get('cache_entries')
    out['cache_entries'] = entries if isinstance(entries, int) and not isinstance(entries, bool) and 0 <= entries <= 1000000 else None
    recent = data.get('recent')
    logs = []
    if isinstance(recent, list):
        for item in recent[:15]:
            if isinstance(item, dict):
                ts, results = item.get('ts'), item.get('results')
                logs.append({'ts': ts if isinstance(ts, (int, float)) and not isinstance(ts, bool) else 0,
                             'query': str(item.get('query', ''))[:120],
                             'cache': str(item.get('cache', ''))[:8],
                             'tier': str(item.get('tier', ''))[:24],
                             'results': results if isinstance(results, int) and not isinstance(results, bool) else 0})
    out['recent'] = logs
    capped = data.get('capped')
    marks = []
    if isinstance(capped, list):
        for item in capped[:8]:
            if isinstance(item, dict):
                marks.append({'provider': str(item.get('provider', ''))[:32], 'reason': str(item.get('reason', ''))[:120]})
    out['capped'] = marks
    return out

def _dashboard_search_router():
    payload = {'online': False}
    try:
        import json as _sr_json
        import urllib.request as _sr_ur
        request = _sr_ur.Request('http://192.168.0.13:8888/stats')
        with _sr_ur.urlopen(request, timeout=2.0) as response:
            raw = response.read().decode('utf-8', errors='replace')
        data = _sr_json.loads(raw) if raw.strip() else None
        if isinstance(data, dict):
            payload = _dashboard_search_router_sanitize(data)
    except Exception:
        payload = {'online': False}
    with STATE_LOCK:
        TELEMETRY['search_router'] = _dashboard_observed('search_router', payload, payload.get('online') is True)
'''


def patch_search_router(source):
    """SPEC 2026-12-08: poll the search-router's own /stats endpoint (LXC 102, http://192.168.0.13:8888/stats)
    in the background collector and expose a whitelisted snapshot as TELEMETRY['search_router'] so the
    Services view can render a SearchRouterCard. /stats itself is left untouched (plain JSON, no keys). An
    unreachable endpoint or malformed JSON degrades to {'online': False} via _dashboard_observed without
    affecting any other telemetry slice. Idempotent (marker + function presence)."""
    marker = '# HOMELAB_SEARCH_ROUTER_V1'
    if marker in source:
        return source
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'update_all'), None)
    if fn is None:
        raise ValueError('update_all not found; search_router patch not applied')
    lines = source.splitlines(keepends=True)
    if 'def _dashboard_search_router(' not in source:
        lines[fn.lineno - 1:fn.lineno - 1] = [SEARCH_ROUTER_HELPER + '\n']
        source = ''.join(lines)
        tree = ast.parse(source)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'update_all')
    added = False
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id == 'futs' and isinstance(node.value, ast.List):
            submitted = {e.args[0].id for e in node.value.elts
                         if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute)
                         and e.func.attr == 'submit' and e.args and isinstance(e.args[0], ast.Name)}
            if '_dashboard_search_router' not in submitted:
                node.value.elts.append(expression('pool.submit(_dashboard_search_router)'))
                added = True
    if added:
        ast.fix_missing_locations(fn)
        lines = source.splitlines(keepends=True)
        lines[fn.lineno - 1:fn.end_lineno] = [ast.unparse(fn) + '\n']
        source = ''.join(lines)
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


SEARCH_ROUTER_STATS_ANCHOR = "    out['tripped_breakers'] = tripped\n"
SEARCH_ROUTER_STATS_BLOCK = """    out['tripped_breakers'] = tripped
    entries = data.get('cache_entries')
    out['cache_entries'] = entries if isinstance(entries, int) and not isinstance(entries, bool) and 0 <= entries <= 1000000 else None
    recent = data.get('recent')
    logs = []
    if isinstance(recent, list):
        for item in recent[:15]:
            if isinstance(item, dict):
                ts, results = item.get('ts'), item.get('results')
                logs.append({'ts': ts if isinstance(ts, (int, float)) and not isinstance(ts, bool) else 0,
                             'query': str(item.get('query', ''))[:120],
                             'cache': str(item.get('cache', ''))[:8],
                             'tier': str(item.get('tier', ''))[:24],
                             'results': results if isinstance(results, int) and not isinstance(results, bool) else 0})
    out['recent'] = logs
    capped = data.get('capped')
    marks = []
    if isinstance(capped, list):
        for item in capped[:8]:
            if isinstance(item, dict):
                marks.append({'provider': str(item.get('provider', ''))[:32], 'reason': str(item.get('reason', ''))[:120]})
    out['capped'] = marks
"""


def patch_search_router_stats(source):
    """SPEC 2026-12-08 round 2: the router's /stats grew cache_entries and recent (last 15 queries).
    Upgrades a helper already deployed with the first SEARCH_ROUTER patch (whose marker makes
    patch_search_router skip) by extending its whitelist; fresh installs already have the fields in
    SEARCH_ROUTER_HELPER and only get the marker. Idempotent."""
    marker = '# HOMELAB_SEARCH_ROUTER_STATS_V1'
    if marker in source:
        return source
    if SEARCH_ROUTER_STATS_ANCHOR not in source:
        raise ValueError('search_router sanitize not found; stats patch not applied')
    if "out['cache_entries']" not in source:
        source = source.replace(SEARCH_ROUTER_STATS_ANCHOR, SEARCH_ROUTER_STATS_BLOCK, 1)
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_search_router_capped(source):
    """SPEC 2026-12-08 round 3: the router records cap hits durably (a 402 stays visible after a
    breaker reset clears the breakers table) and exposes them as this month's `capped` list. The
    provider meters only count successful router calls, so a cap hit is the honest signal. This
    whitelists `capped` into telemetry.search_router. Applied after patch_search_router_stats.
    Idempotent."""
    marker = '# HOMELAB_SEARCH_ROUTER_CAPPED_V1'
    if marker in source:
        return source
    if "out['capped']" not in source:
        anchor = "    out['recent'] = logs\n    return out\n"
        if source.count(anchor) != 1:
            raise ValueError('search_router sanitize anchor not found; capped patch not applied')
        source = source.replace(anchor, anchor.replace(
            '    return out\n',
            "    capped = data.get('capped')\n"
            "    marks = []\n"
            "    if isinstance(capped, list):\n"
            "        for item in capped[:8]:\n"
            "            if isinstance(item, dict):\n"
            "                marks.append({'provider': str(item.get('provider', ''))[:32], 'reason': str(item.get('reason', ''))[:120]})\n"
            "    out['capped'] = marks\n"
            '    return out\n', 1))
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


SEARCH_ROUTER_ACTION_HELPERS = '''
def _dashboard_search_router_post(path, data=None, timeout=5.0):
    import urllib.request
    request = urllib.request.Request('http://192.168.0.13:8888' + path,
                                     data=json.dumps(data if data is not None else {}).encode('utf-8'),
                                     headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8', errors='replace'))

def _dashboard_search_router_body(handler):
    try:
        length = int(handler.headers.get('Content-Length', '0'))
    except ValueError:
        length = -1
    raw = handler.rfile.read(length).decode('utf-8', errors='replace') if 0 < length <= 8192 else ''
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}

def _dashboard_search_router_send(handler, payload, status=200):
    raw = json.dumps(payload).encode('utf-8')
    handler._dashboard_send(raw, 'application/json', 'no-store', status=status)

def _dashboard_search_router_test(query):
    import time
    import urllib.parse
    import urllib.request
    url = 'http://192.168.0.13:8888/search?' + urllib.parse.urlencode({'q': query, 'format': 'json'})
    started = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(url), timeout=15.0) as response:
        body = response.read()
        cache = response.headers.get('X-Search-Cache') or ''
        tier = response.headers.get('X-Search-Tier') or ''
    latency_ms = int((time.monotonic() - started) * 1000)
    results = []
    try:
        for item in json.loads(body).get('results', [])[:3]:
            if isinstance(item, dict):
                results.append({'title': str(item.get('title') or '')[:120],
                                'url': str(item.get('url') or '')[:300]})
    except Exception:
        pass
    return {'cache': cache[:8], 'tier': tier[:24], 'latency_ms': latency_ms, 'results': results}
'''

SEARCH_ROUTER_ACTION_ROUTES = """        elif self.path == "/api/action/search-cache-clear":
            try:
                _dashboard_search_router_send(self, {'ok': True, 'result': _dashboard_search_router_post('/cache/clear')})
            except Exception:
                _dashboard_search_router_send(self, {'ok': False, 'error': 'Search router unreachable'}, status=502)
        elif self.path == "/api/action/search-breaker-reset":
            provider = str(_dashboard_search_router_body(self).get('provider') or '').strip().lower()
            try:
                _dashboard_search_router_send(self, {'ok': True, 'result': _dashboard_search_router_post('/breaker/reset', {'provider': provider or 'all'})})
            except Exception:
                _dashboard_search_router_send(self, {'ok': False, 'error': 'Search router unreachable'}, status=502)
        elif self.path == "/api/action/search-test":
            query = str(_dashboard_search_router_body(self).get('query') or '').strip()[:200]
            if not query:
                _dashboard_search_router_send(self, {'ok': False, 'error': 'Enter a query first.'}, status=400)
                return
            try:
                _dashboard_search_router_send(self, dict(ok=True, **_dashboard_search_router_test(query)))
            except Exception:
                _dashboard_search_router_send(self, {'ok': False, 'error': 'Search router unreachable'}, status=502)
"""


def patch_search_router_actions(source):
    """SPEC 2026-12-08 round 2: same-origin-proxied actions for the Search Router card. Each runs
    after _dashboard_action_allowed + qwen_proxy.check_action_body (the /api/action/ prefix guards),
    so only the homepage can reach them: search-cache-clear and search-breaker-reset forward JSON
    bodies to the router's LAN-only POST endpoints; search-test runs a query through the router and
    returns cache tier, latency and the top 3 results. Idempotent."""
    marker = '# HOMELAB_SEARCH_ROUTER_ACTIONS_V1'
    if marker in source:
        return source
    route_anchor = '        else:\n            self.send_response(404)\n            self.end_headers()\n'
    if source.count(route_anchor) != 1:
        raise ValueError('do_POST 404 anchor not unique; search_router actions patch not applied')
    source = source.replace(route_anchor, SEARCH_ROUTER_ACTION_ROUTES + route_anchor, 1)
    class_anchor = 'class DashboardHandler('
    if source.count(class_anchor) != 1:
        raise ValueError('DashboardHandler class anchor not unique; search_router actions patch not applied')
    source = source.replace(class_anchor, SEARCH_ROUTER_ACTION_HELPERS + '\n' + class_anchor, 1)
    source += '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


# Same mark as brand-icon.svg (dark-theme primary-container / on-primary-container). Keep the two in sync.
# Dark-theme surface (generated, seed #1f4d45, Fidelity, spec 2025): manifest theme/background colour.
BRAND_SURFACE = '#091613'
BRAND_ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="128" fill="#1f4d45"/><path d="M256 112 L404 230 Q412 236 412 246 V372 Q412 400 384 400 H128 Q100 400 100 372 V246 Q100 236 108 230 Z" fill="#8ebdb2" stroke="#8ebdb2" stroke-width="16" stroke-linejoin="round"/><rect x="152" y="252" width="208" height="34" rx="12" fill="#1f4d45"/><circle cx="330" cy="269" r="8" fill="#8ebdb2"/><rect x="152" y="302" width="208" height="34" rx="12" fill="#1f4d45"/><circle cx="330" cy="319" r="8" fill="#8ebdb2"/><rect x="152" y="352" width="208" height="34" rx="12" fill="#1f4d45"/><circle cx="330" cy="369" r="8" fill="#8ebdb2"/></svg>'


def patch_m3_brand(source):
    """Material 3 app icon (brand-icon.svg) for /icon.svg and manifest colours from the generated M3 dark surface.
    Idempotent and re-runnable: it rewrites the icon and colours every deploy, so palette changes reach the server."""
    import re
    source, n = re.subn(r'ICON_SVG = """.*?"""', lambda m: 'ICON_SVG = """' + BRAND_ICON_SVG + '"""', source, count=1, flags=re.S)
    assert n == 1, 'ICON_SVG not found'
    source = re.sub(r'"(background_color|theme_color)": "#[0-9a-fA-F]{6}"', lambda m: '"' + m.group(1) + '": "' + BRAND_SURFACE + '"', source)
    if '# HOMELAB_M3_BRAND_V1' not in source:
        source += '\n# HOMELAB_M3_BRAND_V1\n'
    compile(source, '<dashboard>', 'exec')
    return source


COMPRESSION_HELPERS = '''
def _dashboard_etag(body):
    import hashlib
    return '"' + hashlib.sha256(body).hexdigest()[:16] + '"'

_DASHBOARD_GZIP = {}
_DASHBOARD_GZIP_LOCK = __import__('threading').Lock()

def _dashboard_gzip(body, etag=None):
    import gzip
    if etag is None:
        return gzip.compress(body, compresslevel=6, mtime=0)
    with _DASHBOARD_GZIP_LOCK:
        hit = _DASHBOARD_GZIP.get(etag)
        if hit is not None:
            return hit
    comp = gzip.compress(body, compresslevel=9, mtime=0)
    with _DASHBOARD_GZIP_LOCK:
        if len(_DASHBOARD_GZIP) >= 16:
            _DASHBOARD_GZIP.clear()
        _DASHBOARD_GZIP[etag] = comp
        return comp

'''

COMPRESSION_SEND = '''    def _dashboard_send(self, body, content_type, cache_control, etag=None):
        gz = 'gzip' in self.headers.get('Accept-Encoding', '') and len(body) > 1024
        if etag:
            sent = [t.strip().replace('-gz"', '"') for t in self.headers.get('If-None-Match', '').split(',')]
            if etag in sent:
                self.send_response(304)
                self.send_header('ETag', etag[:-1] + '-gz"' if gz else etag)
                self.send_header('Cache-Control', cache_control)
                self.send_header('Vary', 'Accept-Encoding')
                self.end_headers()
                return
        if gz:
            body = _dashboard_gzip(body, etag)
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', cache_control)
        self.send_header('Vary', 'Accept-Encoding')
        if etag:
            self.send_header('ETag', etag[:-1] + '-gz"' if gz else etag)
        if gz:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

'''


def patch_compression(source):
    """Gzip the page and React bundles, and give the bundles an ETag so a reload revalidates with a 304.
    The page itself stays no-cache: the server bakes live telemetry into it on every request."""
    marker = '# HOMELAB_COMPRESSION_V1'
    if marker in source:
        return source
    html = ('            self.send_response(200)\n'
            '            self.send_header("Content-Type", "text/html; charset=utf-8")\n'
            '            self.send_header("Cache-Control", "no-cache")\n'
            '            self.end_headers()\n'
            '            self.wfile.write(body)\n')
    static = ('                self.send_response(200)\n'
              '                self.send_header("Content-Type", "application/javascript; charset=utf-8")\n'
              '                self.send_header("Cache-Control", "public, max-age=86400")\n'
              '                self.end_headers()\n'
              '                self.wfile.write(body)\n')
    handler = 'class DashboardHandler(BaseHTTPRequestHandler):\n'
    for needle in (html, static, handler):
        if source.count(needle) != 1:
            raise ValueError('dashboard handler shape changed; compression patch not applied')
    source = source.replace(html, '            self._dashboard_send(body, "text/html; charset=utf-8", "no-cache")\n')
    source = source.replace(static, '                self._dashboard_send(body, "application/javascript; charset=utf-8", "public, max-age=86400", _dashboard_etag(body))\n')
    source = source.replace(handler, marker + '\n' + COMPRESSION_HELPERS + handler + COMPRESSION_SEND)
    compile(source, '<dashboard>', 'exec')
    return source


FONTS_ROUTE = r'''        elif self.path.startswith("/static/fonts/"):
            m = re.fullmatch(r"/static/fonts/([a-z0-9-]+\.woff2)", self.path)
            if not m:
                self.send_error(404, "Not Found")
                return
            fonts_dir = os.environ.get("HOMELAB_FONTS_DIR", "/opt/homelab-dashboard/fonts")
            fpath = os.path.join(fonts_dir, m.group(1))
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    body = f.read()
                self._dashboard_send(body, "font/woff2", "public, max-age=31536000, immutable", _dashboard_etag(body))
                return
            self.send_error(404, "Not Found")
            return
'''


def patch_fonts(source):
    """Serve immutable woff2 font files from /opt/homelab-dashboard/fonts/ with strict allowlist."""
    marker = '# HOMELAB_FONTS_V1'
    if marker in source:
        return source
    target = '        elif self.path in ("/static/react.js", "/static/react-dom.js"):\n'
    if target not in source:
        raise ValueError('static file route shape changed; fonts patch not applied')
    replacement = marker + '\n' + FONTS_ROUTE + target
    source = source.replace(target, replacement, 1)
    compile(source, '<dashboard>', 'exec')
    return source


INLINE_SAFE_OLD = '''            rendered = INDEX_HTML.replace(
                "/*__INITIAL_TELEMETRY_SLOT__*/",
                f"window.__INITIAL_TELEMETRY__ = {initial_json};"
            )
'''

INLINE_SAFE_NEW = r'''            # HOMELAB_INLINE_SAFE_V1: telemetry carries raw syslog text. Escape it so no log line can close the
            # inline <script>, and allow only this response's own scripts (nonce) in case anything slips through.
            for raw, safe in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), (" ", "\\u2028"), (" ", "\\u2029")):
                initial_json = initial_json.replace(raw, safe)
            import secrets
            nonce = secrets.token_urlsafe(16)
            csp = f"script-src 'nonce-{nonce}'; object-src 'none'; base-uri 'none'"
            rendered = INDEX_HTML.replace("<script", f'<script nonce="{nonce}"').replace(
                "<head>", f'<head><meta http-equiv="Content-Security-Policy" content="{csp}">', 1
            ).replace(
                "/*__INITIAL_TELEMETRY_SLOT__*/",
                f"window.__INITIAL_TELEMETRY__ = {initial_json};"
            )
'''


def patch_inline_safe(source):
    """Close the stored-XSS path from syslog text into the page: escape the inlined telemetry and add a nonce CSP.
    The nonce is applied to INDEX_HTML before telemetry is inserted, so injected text can never carry it."""
    if '# HOMELAB_INLINE_SAFE_V1' in source:
        return source
    if source.count(INLINE_SAFE_OLD) != 1:
        raise ValueError('page render block changed; inline-safety patch not applied')
    source = source.replace(INLINE_SAFE_OLD, INLINE_SAFE_NEW)
    compile(source, '<dashboard>', 'exec')
    return source


HARDEN_HELPERS = '''
def _dashboard_host_ok(handler):
    # DNS rebinding guard: answer only for LAN IPs, single-label names and .lan names, never an outside domain that
    # has been pointed at this address.
    import ipaddress
    host = (handler.headers.get('Host') or '').strip().lower()
    if host.startswith('['):
        if ']' not in host:
            return False
        host = host[1:host.index(']')]
    elif host.count(':') == 1:
        host = host.rsplit(':', 1)[0]
    if not host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return host == 'localhost' or '.' not in host or host.endswith('.lan')

'''


def patch_hardening(source):
    """Red-team fixes: frame protection on the page and bundles (a <meta> CSP cannot set frame-ancestors), a Host check
    against DNS rebinding on every request, and a socket timeout so slow clients cannot hold the server's threads."""
    marker = '# HOMELAB_HARDENING_V1'
    if marker in source:
        return source
    handler = 'class DashboardHandler(BaseHTTPRequestHandler):\n'
    send = "        self.send_header('Content-Length', str(len(body)))\n"
    get, post = '    def do_GET(self):\n', '    def do_POST(self):\n'
    for needle in (handler, send, get, post):
        if source.count(needle) != 1:
            raise ValueError('dashboard handler shape changed; hardening patch not applied')
    guard = "        if not _dashboard_host_ok(self):\n            self.send_error(421, 'Misdirected request')\n            return\n"
    source = source.replace(handler, marker + '\n' + HARDEN_HELPERS + handler + '    timeout = 60\n')
    source = source.replace(send, "        self.send_header('X-Frame-Options', 'DENY')\n"
                                  "        self.send_header('Content-Security-Policy', \"frame-ancestors 'none'\")\n"
                                  "        self.send_header('X-Content-Type-Options', 'nosniff')\n" + send)
    source = source.replace(get, get + guard).replace(post, post + guard)
    compile(source, '<dashboard>', 'exec')
    return source


WIDGET_HELPERS = r'''
def _dashboard_widget_summary(now=None):
    # Home-screen widget, at a glance: the gaming PC (headline), downloads, and problems (empty when all is well).
    # Same freshness rules as the app: readings older than 45 s are stale; a missing reading is null, never zero.
    import json, time as _time
    now = _time.time() if now is None else now
    try:
        ids = json.load(open('/opt/homelab-dashboard/catalog.json', encoding='utf-8'))
    except Exception:
        ids = []
    with STATE_LOCK:
        t = json.loads(json.dumps(TELEMETRY))
    def obj(v):
        return v if isinstance(v, dict) else {}
    def fresh_src(s):
        s = obj(s); last = s.get('last_success_at')
        return s.get('online') is True and isinstance(last, (int, float)) and now - last < 45 and not s.get('error')
    def number(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None
    updated = t.get('updated_at')
    fresh = isinstance(updated, (int, float)) and now - updated < 45
    media, ai_t, services = obj(t.get('media')), obj(t.get('ai')), obj(t.get('services'))
    # Services Ryan stops on purpose (30 Nov 2026): Minecraft's Java server sits between sessions, so a closed
    # port is its normal state, not a failure. They count as neither up nor down and raise no problem.
    expected_stopped = {'minecraft'}

    direct = {'openwebui': ai_t.get('webui'), 'pve': t.get('pve'), 'unraid': t.get('unraid'), 'scrutiny': t.get('scrutiny'),
              'syslog': t.get('syslog'), 'netalertx': t.get('netalertx'), 'sabnzbd': media.get('sabnzbd'),
              'sonarr': media.get('sonarr'), 'readarr': media.get('readarr'), 'prowlarr': media.get('prowlarr'),
              'jellyfin': media.get('jellyfin')}
    def state(sid):
        source = direct.get(sid)
        value = source.get('online') if isinstance(source, dict) and source.get('online') is not None else services.get(sid)
        if value is None:
            return None
        if sid in expected_stopped and value is False:
            return 'stopped'
        if not fresh:
            return 'stale'
        if isinstance(source, dict) and isinstance(source.get('last_success_at'), (int, float)) and now - source['last_success_at'] > 45:
            return 'stale'
        if not isinstance(source, dict) and isinstance(services.get('last_success_at'), (int, float)) and now - services['last_success_at'] > 45:
            return 'stale'
        return value
    states = [state(i) for i in ids] if updated else []
    known = [s for s in states if s is not None and s != 'stopped']  # stopped on purpose is neither up nor down
    up, down = sum(1 for s in known if s is True), sum(1 for s in known if s is False)
    # Gaming PC: router state (does not touch the model, so idle sleep still works) and one cached GPU read.
    pc = {'state': 'unknown', 'model': None, 'gpu': None}
    try:
        import ai_monitor
        desk = obj(ai_monitor.snapshot().get('desktop'))
        if not fresh_src(desk):
            pc['state'] = 'off'
        else:
            kvd = obj(ai_monitor.snapshot().get('kv'))
            q4d = obj(ai_monitor.snapshot().get('qwen4'))   # Qwen4 35B on Basalt (:8095), 5 Dec 2026
            flashd = obj(ai_monitor.snapshot().get('flash'))   # Flash Smart on Basalt (:8090), added 30 Nov 2026
            nemod = obj(ai_monitor.snapshot().get('nemo'))   # NemoChonk 95B on Basalt (:8096), 18 Dec 2026
            glimmerd = obj(ai_monitor.snapshot().get('glimmer'))  # Muse-Glimmer 30B on EXL3 (:8098), 19 Dec 2026
            models = [m for m in (desk.get('models') or [])
                      + ((kvd.get('models') or []) if fresh_src(kvd) else [])
                      + ((q4d.get('models') or []) if fresh_src(q4d) else [])
                      + ((flashd.get('models') or []) if fresh_src(flashd) else [])
                      + ((nemod.get('models') or []) if fresh_src(nemod) else [])
                      + ((glimmerd.get('models') or []) if fresh_src(glimmerd) else []) if isinstance(m, dict)]
            loaded = next((m.get('id') for m in models if m.get('state') == 'loaded'), None)
            loading = next((m.get('id') for m in models if m.get('state') == 'loading'), None)
            pc['model'] = loaded or loading
            pc['state'] = 'generating' if loaded and desk.get('is_active') else 'model_loaded' if loaded else 'loading' if loading else 'idle'
            if desk.get('is_active') and isinstance(desk.get('active_speed'), (int, float)):
                pc['tok_s'] = desk['active_speed']
            ai_monitor.pc_gpu_poll(now)
            g = ai_monitor._pc_gpu.get('latest')
            if isinstance(g, dict) and isinstance(g.get('observed_at'), (int, float)) and now - g['observed_at'] < 60:
                pc['gpu'] = {k: g.get(k) for k in ('power_w', 'temperature_c', 'utilization_pct', 'vram_used_mib', 'vram_total_mib')}
    except Exception:
        pass
    sab = obj(media.get('sabnzbd'))
    if fresh_src(sab):
        q = number(sab.get('queue'))
        speed = str(sab.get('speed') or '').strip()
        moving = bool(speed) and not speed.startswith('0.00') and not speed.startswith('0 ')
        downloads = {'state': 'active' if moving or (q or 0) > 0 else 'idle', 'speed': speed or None, 'queue': q}
    else:
        downloads = {'state': 'unknown', 'speed': None, 'queue': None}
    problems = []
    if not fresh:
        problems.append('No fresh readings')
    else:
        if down:
            problems.append(f"{down} {'service' if down == 1 else 'services'} down")
        dns = obj(t.get('pihole')).get('status')
        if dns == 'paused':
            problems.append('DNS blocking paused')
        elif dns == 'mixed':
            problems.append('DNS blocking mixed')
        scr = obj(t.get('scrutiny'))
        if fresh_src(scr) and any(isinstance(d, dict) and d.get('healthy') is False for d in scr.get('drives') or []):
            problems.append('Drive health warning')
        sl = obj(t.get('syslog'))
        if fresh_src(sl) and (number(sl.get('errors_24h')) or 0) > 0:
            n = int(sl['errors_24h']); problems.append(f"{n} log {'error' if n == 1 else 'errors'}")
    try:
        import storage_monitor
        _cs = getattr(storage_monitor, 'cached_snapshot', None)
        _snap = json.loads(_cs(3600, sections='recovery')) if callable(_cs) else storage_monitor.snapshot(60)
        latest = obj(obj(obj(_snap.get('activity')).get('recovery')).get('backup')).get('latest')
        if isinstance(latest, dict) and latest.get('status') not in (None, 'OK'):
            problems.append('Backup job failed')
    except Exception:
        pass
    headline = {'off': 'PC asleep or off', 'idle': 'PC on · no model loaded', 'loading': 'Loading a model',
                'model_loaded': 'Model loaded', 'generating': 'Generating', 'unknown': 'PC status unknown'}[pc['state']]
    return {'status': 'attention' if problems else 'all_up', 'headline': headline, 'pc': pc, 'downloads': downloads,
            'problems': problems, 'services_up': up if fresh else None, 'services_known': len(known) if fresh else None,
            'updated_at': updated if isinstance(updated, (int, float)) else None}

'''


def patch_widget(source):
    """GET /api/widget: the home-screen widget's compact summary, computed with the app's rules (catalog.json from build)."""
    marker = '# HOMELAB_WIDGET_V2'
    if marker in source:
        return source
    handler = 'class DashboardHandler(BaseHTTPRequestHandler):\n'
    old = '# HOMELAB_WIDGET_V1\n'
    if source.count(old) == 1 and source.count(handler) == 1:
        # Upgrade: swap the V1 helpers (between the marker and the handler class) for the current ones.
        i, j = source.index(old), source.index(handler)
        source = source[:i] + marker + '\n' + WIDGET_HELPERS + source[j:]
        compile(source, '<dashboard>', 'exec')
        return source
    route_at = '        if self.path.startswith("/api/telemetry"):\n'
    for needle in (handler, route_at):
        if source.count(needle) != 1:
            raise ValueError('dashboard handler shape changed; widget patch not applied')
    route = ('        if self.path == "/api/widget":\n'
             '            body = json.dumps(_dashboard_widget_summary()).encode("utf-8")\n'
             '            self.send_response(200)\n'
             '            self.send_header("Content-Type", "application/json")\n'
             '            self.send_header("Cache-Control", "no-store")\n'
             '            self.end_headers()\n'
             '            self.wfile.write(body)\n'
             '            return\n')
    source = source.replace(handler, marker + '\n' + WIDGET_HELPERS + handler)
    source = source.replace(route_at, route + route_at)
    compile(source, '<dashboard>', 'exec')
    return source


def patch_ai_live(source):
    """GET /api/ai/live: the Local AI page says someone is watching (every 2 s while open), so ai_monitor polls the gaming
    PC fast for 30 s (live tokens/s, GPU metrics) and returns the small live snapshot. Without it the monitor stays quiet
    and the model can reach llama.cpp's idle sleep."""
    marker = '# HOMELAB_AI_LIVE_V2'
    if marker in source:
        return source
    route = (f'        {marker}\n'
             '        if self.path == "/api/ai/live":\n'
             '            import ai_monitor\n'
             '            ai_monitor.request_live()\n'
             '            body = json.dumps(ai_monitor.live_snapshot()).encode("utf-8")\n'
             '            self.send_response(200)\n'
             '            self.send_header("Content-Type", "application/json")\n'
             '            self.send_header("Cache-Control", "no-store")\n'
             '            self.end_headers()\n'
             '            self.wfile.write(body)\n'
             '            return\n')
    old = ('        # HOMELAB_AI_LIVE_V1\n'
           '        if self.path == "/api/ai/live":\n'
           '            import ai_monitor\n'
           '            ai_monitor.request_live()\n'
           '            self.send_response(204)\n'
           '            self.send_header("Cache-Control", "no-store")\n'
           '            self.end_headers()\n'
           '            return\n')
    if source.count(old) == 1:
        source = source.replace(old, route)
    else:
        route_at = '        if self.path.startswith("/api/telemetry"):\n'
        if source.count(route_at) != 1:
            raise ValueError('dashboard handler shape changed; ai-live patch not applied')
        source = source.replace(route_at, route + route_at)
    compile(source, '<dashboard>', 'exec')
    return source


def patch_ai_queue(source):
    """GET /api/ai/queue: the GPU session-lease state (who holds the GPU, who waits in line). The lease lives inside
    the gpu_broker process on :8000, so this proxies its small /queue/status JSON for the Local AI page row."""
    marker = '# HOMELAB_AI_QUEUE_V1'
    route_at_marker = '        if self.path.startswith("/api/telemetry"):'
    # Self-heal (14 Nov deploy): an earlier run of this patch had no newline after the marker, so on the live
    # file the marker joined the telemetry route line and commented it out. The marker guard would then skip
    # the patch forever; split the line back first (the queue route is already in the live file, so do not re-add).
    joined = marker + route_at_marker
    if joined in source:
        source = source.replace(joined, marker + chr(10) + route_at_marker + chr(10), 1)
        compile(source, '<dashboard>', 'exec')
        return source
    if marker in source:
        return source
    route = ('        if self.path == "/api/ai/queue":\n'
             '            import urllib.request\n'
             '            try:\n'
             '                body = urllib.request.urlopen("http://127.0.0.1:8000/queue/status", timeout=2).read()\n'
             '            except Exception:\n'
             '                body = b\'{"enabled": false, "holder": null, "queue": []}\'\n'
             '            self.send_response(200)\n'
             '            self.send_header("Content-Type", "application/json")\n'
             '            self.send_header("Cache-Control", "no-store")\n'
             '            self.end_headers()\n'
             '            self.wfile.write(body)\n'
             '            return\n')
    route_at = route_at_marker + chr(10)
    if source.count(route_at) != 1:
        raise ValueError('dashboard handler shape changed; ai-queue patch not applied')
    source = source.replace(route_at, route + marker + '\n' + route_at)
    compile(source, '<dashboard>', 'exec')
    # the marker MUST keep the telemetry route live on its own line: a joined comment silently turns
    # /api/telemetry into the HTML fallback (the deploy 2026-11-14 caused on LXC 104; caught by the UI checks).
    if marker + '\n' + route_at not in source:
        raise ValueError('ai-queue patch must leave the telemetry route uncommented')
    return source


def patch_ai_monitor(source):
    """GET /api/ai/monitor: the Engine monitor payload for the panel at the top of Local AI (21 Nov 2026). The
    ai_monitor collector loop builds it (at most every 2 s, only while the Local AI page is open), so this route
    only says someone is watching and returns the cached payload: it never fetches from the gaming PC on the
    request path, and it cannot load a model, wake the PC or touch the GPU queue."""
    marker = '# HOMELAB_AI_MONITOR_V1'
    if marker in source:
        return source
    # The marker goes at the END of the inserted block, on its own line: a marker that joins the next line
    # comments out the /api/telemetry route (the 14 Nov 2026 deploy on LXC 104).
    route = ('        if self.path == "/api/ai/monitor":\n'
             '            import ai_monitor\n'
             '            ai_monitor.request_live()\n'
             '            body = json.dumps(ai_monitor.monitor_snapshot()).encode("utf-8")\n'
             '            self.send_response(200)\n'
             '            self.send_header("Content-Type", "application/json")\n'
             '            self.send_header("Cache-Control", "no-store")\n'
             '            self.end_headers()\n'
             '            self.wfile.write(body)\n'
             '            return\n')
    route_at = '        if self.path.startswith("/api/telemetry"):\n'
    if source.count(route_at) != 1:
        raise ValueError('dashboard handler shape changed; ai-monitor patch not applied')
    source = source.replace(route_at, route + marker + '\n' + route_at)
    compile(source, '<dashboard>', 'exec')
    if marker + '\n' + route_at not in source:
        raise ValueError('ai-monitor patch must leave the telemetry route uncommented')
    return source


def patch_storage_fast(source):
    """/api/storage from the collector's in-memory snapshot (rebuilt every 10 s), gzipped: about 0.4 s became a few ms,
    so the Overview's activity and backup rows are there as soon as the app or site opens."""
    marker = '# HOMELAB_STORAGE_FAST_V1'
    if marker in source:
        return source
    old = ('                body = json.dumps(storage_monitor.snapshot(window)).encode("utf-8")\n'
           '            except Exception:\n'
           '                self.send_error(503, "Storage history unavailable")\n'
           '                return\n'
           '            self.send_response(200)\n'
           '            self.send_header("Content-Type", "application/json")\n'
           '            self.send_header("Cache-Control", "no-store")\n'
           '            self.end_headers()\n'
           '            self.wfile.write(body)\n'
           '            return\n')
    new = ('                body = storage_monitor.cached_snapshot(window)\n'
           '            except Exception:\n'
           '                self.send_error(503, "Storage history unavailable")\n'
           '                return\n'
           '            self._dashboard_send(body, "application/json", "no-store")\n'
           '            return\n')
    if source.count(old) != 1:
        raise ValueError('storage route shape changed; fast storage patch not applied')
    source = source.replace(old, new) + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


NOW_PLAYING_HELPER = r'''
def _jf_now_playing(sessions):
    """Who is watching what on Jellyfin, without tokens or paths: title, show, user, device, play method, progress."""
    out = []
    for s in sessions or []:
        it = s.get('NowPlayingItem') or {}
        if not it:
            continue
        ps, tc = s.get('PlayState') or {}, s.get('TranscodingInfo') or {}
        run, pos = it.get('RunTimeTicks') or 0, ps.get('PositionTicks') or 0
        poster = it.get('SeriesId') if it.get('Type') == 'Episode' and it.get('SeriesId') else it.get('Id')
        out.append({'title': it.get('Name'), 'series': it.get('SeriesName'), 'season': it.get('ParentIndexNumber'),
                    'episode': it.get('IndexNumber'), 'year': it.get('ProductionYear'), 'type': it.get('Type'),
                    'user': s.get('UserName'), 'device': s.get('DeviceName'), 'client': s.get('Client'),
                    'method': ps.get('PlayMethod'), 'paused': bool(ps.get('IsPaused')),
                    'progress': round(pos / run, 4) if run else None, 'runtime_s': int(run / 1e7) if run else None,
                    'video': tc.get('VideoCodec'), 'height': tc.get('Height'), 'bitrate': tc.get('Bitrate'),
                    'reasons': (tc.get('TranscodeReasons') or [])[:3],
                    'poster': poster if isinstance(poster, str) and len(poster) == 32 else None})
    return out[:8]

'''


def patch_now_playing(source):
    """Jellyfin sessions were only counted; keep a sanitized now-playing list in telemetry too (no extra request), and
    remember the auth header in-process so download_proxy can relay poster images without the token reaching the page."""
    marker = '# HOMELAB_NOW_PLAYING_V1'
    if marker in source:
        return source
    old_count = "            active = sum((1 for s in jf_ses if s.get('NowPlayingItem')))\n"
    old_field = "'active_streams': active,"
    handler = 'class DashboardHandler(BaseHTTPRequestHandler):\n'
    for needle in (old_count, old_field, handler):
        if source.count(needle) != 1:
            raise ValueError('Jellyfin task shape changed; now-playing patch not applied')
    source = source.replace(old_count, old_count + "            globals()['_JF_HDR'] = jf_hdr\n")
    source = source.replace(old_field, "'active_streams': active, 'now_playing': _jf_now_playing(jf_ses),")
    source = source.replace(handler, NOW_PLAYING_HELPER + handler, 1) + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


WIDGET_CLOUD = r'''    try:  # cloud backup problems, from the background-refreshed fleet cache (never a fresh 8 s probe here)
        import update_proxy
        cb = ((update_proxy.FLEET.get('body') or {}).get('cloud_backup')) or {}
        if cb and not cb.get('running'):
            if cb.get('last_failed_start'):
                problems.append('Cloud backup failed')
            elif any(isinstance(x, dict) and x.get('last') and now - x['last'] > (x.get('stale_h') or 36) * 3600 for x in cb.get('sources') or []):
                problems.append('Cloud backup stale')
    except Exception:
        pass
'''


def patch_widget_cloud(source):
    """Add cloud backup failures to the widget's problems, which the Android app also turns into notifications."""
    marker = '# HOMELAB_WIDGET_CLOUD_V1'
    if marker in source:
        return source
    anchor = "    return {'status': 'attention' if problems else 'all_up',"
    if source.count(anchor) != 1:
        raise ValueError('widget summary shape changed; cloud problems not added')
    source = source.replace(anchor, WIDGET_CLOUD + anchor) + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


WIDGET_DNS = r'''    # DNS blocking as the Quick Settings tile shows it: on, paused (with Pi-hole's own seconds left) or unknown.
    _ph = t.get('pihole') if isinstance(t.get('pihole'), dict) else {}
    _blocking = _ph.get('blocking') if fresh and isinstance(_ph.get('blocking'), bool) else None
    _timer = _ph.get('timer') if isinstance(_ph.get('timer'), (int, float)) and not isinstance(_ph.get('timer'), bool) and _ph.get('timer') > 0 else None
    widget_dns = {'status': (_ph.get('status') or 'unknown') if fresh else 'unknown', 'blocking': _blocking,
                  'seconds_left': int(_timer) if _blocking is False and _timer else None}
'''


def patch_widget_dns(source):
    """Add the live DNS blocking state to /api/widget, so the Android DNS tile shows On or Paused (and time left)."""
    marker = '# HOMELAB_WIDGET_DNS_V1'
    if marker in source:
        return source
    anchor = "    return {'status': 'attention' if problems else 'all_up',"
    if source.count(anchor) != 1:
        raise ValueError('widget summary shape changed; DNS state not added')
    source = source.replace(anchor, WIDGET_DNS + "    return {'dns': widget_dns, 'status': 'attention' if problems else 'all_up',") + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


WIDGET_BASALT = r"""    # The Basalt servers (Flash Smart :8090, Inkling :8093) are the other GPU engines: llama-server's model list never
    # shows them, so with no llama model loaded a loaded Basalt server (fresh /health read from ai_monitor) is the
    # PC's model. Engines are one-at-a-time.
    try:
        import ai_monitor as _aim
        _ais = _aim.snapshot()
        for _ek in ('qwen4', 'flash', 'nemo', 'glimmer'):
            _st = obj(_ais.get(_ek))
            if pc['state'] == 'idle' and fresh_src(_st) and _st.get('loaded') is True:
                pc['state'], pc['model'] = 'model_loaded', str(_st.get('model') or _ek)
                break
    except Exception:
        pass
"""


def patch_widget_basalt(source):
    """Count a loaded Basalt server in /api/widget's PC state, so the headline stops saying 'no model loaded' while it runs."""
    marker = '# HOMELAB_WIDGET_BASALT_V1'
    if marker in source:
        return source
    anchor = "    headline = {'off': 'PC asleep or off',"
    if source.count(anchor) != 1:
        raise ValueError('widget summary shape changed; Basalt state not added')
    source = source.replace(anchor, WIDGET_BASALT + anchor) + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


# The engine loop as patch_widget_basalt wrote it before Flash Smart (:8090) was collected: a live server carries this
# text, and its HOMELAB_WIDGET_BASALT_V1 marker makes that patch return early, so editing WIDGET_BASALT alone would
# never reach it. patch_widget_basalt_flash upgrades it in place.
WIDGET_BASALT_INK_ONLY = "        for _ek in ('ink',):\n"
WIDGET_BASALT_ENGINES = "        for _ek in ('qwen4', 'flash', 'nemo', 'glimmer'):\n"


def patch_widget_basalt_flash(source):
    """Recognise a loaded Flash Smart (:8090) in /api/widget's PC state and model (spec flash-smart-dashboard, B2).
    Idempotent in three ways, because deploy re-patches the live source: a file that already carries the new engine
    tuple is only marked, a file with the old ('ink',) tuple is upgraded in place, and a file with no Basalt block at
    all (patch_widget_basalt never ran on it) is left alone instead of raising."""
    marker = '# HOMELAB_WIDGET_BASALT_FLASH_V1'
    if marker in source:
        return source
    if WIDGET_BASALT_ENGINES not in source:
        if WIDGET_BASALT_INK_ONLY not in source:
            return source
        source = source.replace(WIDGET_BASALT_INK_ONLY, WIDGET_BASALT_ENGINES, 1)
    out = source + '\n' + marker + '\n'
    compile(out, '<dashboard>', 'exec')
    return out


WIDGET_STOPPED_CONSTANT = ("    # Services Ryan stops on purpose (30 Nov 2026): Minecraft's Java server sits between sessions, so a closed\n"
    "    # port is its normal state, not a failure. They count as neither up nor down and raise no problem.\n"
    "    expected_stopped = {'minecraft'}\n\n")
WIDGET_STOPPED_BRANCH = "        if sid in expected_stopped and value is False:\n            return 'stopped'\n"
WIDGET_STOPPED_KNOWN = "    known = [s for s in states if s is not None]\n"
WIDGET_STOPPED_KNOWN_FIXED = "    known = [s for s in states if s is not None and s != 'stopped']  # stopped on purpose is neither up nor down\n"
WIDGET_STOPPED_ANCHOR = "        if value is None:\n            return None\n"


def patch_widget_minecraft_stopped(source):
    """Keep stopped-on-purpose services out of /api/widget's counts (spec 2 follow-up, 30 Nov 2026).
    Idempotent: a file that already carries the stopped handling only gets the marker, a file with the old plain
    known line is upgraded in place, and a file with a mangled summary raises. The fresh-install path gets the full
    text from WIDGET_HELPERS, so an already-marked file is never rewritten."""
    marker = '# HOMELAB_WIDGET_MINECRAFT_STOPPED_V1'
    if marker in source:
        return source
    if 'expected_stopped' in source:
        # Fresh file: the stopped handling is already inline in the helpers. Only the marker is missing.
        out = source + '\n' + marker + '\n'
        compile(out, '<dashboard>', 'exec')
        return out
    anchor_def_state = '    def state(sid):\n'
    if source.count(anchor_def_state) != 1:
        raise ValueError('widget summary shape changed; stopped-on-purpose list not added')
    if source.count(WIDGET_STOPPED_ANCHOR) != 1 or source.count(WIDGET_STOPPED_KNOWN) != 1:
        raise ValueError('widget summary shape changed; stopped-on-purpose list not added')
    source = source.replace(anchor_def_state, WIDGET_STOPPED_CONSTANT + anchor_def_state, 1)
    source = source.replace(WIDGET_STOPPED_ANCHOR, WIDGET_STOPPED_ANCHOR + WIDGET_STOPPED_BRANCH, 1)
    source = source.replace(WIDGET_STOPPED_KNOWN, WIDGET_STOPPED_KNOWN_FIXED, 1)
    out = source + '\n' + marker + '\n'
    compile(out, '<dashboard>', 'exec')
    return out


WIDGET_MORE = r"""    # Widget v2 (Android 1.10): storage, network and DNS, now playing and pending updates. Each block is null when its
    # source isn't fresh, so the widget shows a dash instead of a wrong number.
    _ur = obj(t.get('unraid'))
    widget_storage = None
    if fresh and fresh_src(_ur):
        _scr = obj(t.get('scrutiny'))
        widget_storage = {'array_pct': number(_ur.get('array_pct')), 'array_free_tb': number(_ur.get('array_free_tb')),
                          'cache_pct': number(_ur.get('cache_pct')),
                          'drives_ok': (not any(isinstance(x, dict) and x.get('healthy') is False for x in _scr.get('drives') or []))
                                       if fresh_src(_scr) else None}
    _sp, _ph3 = obj(t.get('speedtest')), obj(t.get('pihole'))
    widget_network = {'down_mbps': number(_sp.get('dl')) if fresh and fresh_src(_sp) else None,
                      'up_mbps': number(_sp.get('ul')) if fresh and fresh_src(_sp) else None,
                      'ping_ms': number(_sp.get('ping')) if fresh and fresh_src(_sp) else None,
                      'dns_blocked_pct': number(_ph3.get('pct')) if fresh and fresh_src(_ph3) else None}
    _jf = obj(media.get('jellyfin'))
    widget_media = None
    if fresh and fresh_src(_jf):
        _np = [x for x in _jf.get('now_playing') or [] if isinstance(x, dict)]
        _first = None
        if _np:
            x = _np[0]
            _ep = (f"S{x['season']}E{x['episode']}" if isinstance(x.get('season'), int) and isinstance(x.get('episode'), int) else None)
            _first = {'title': x.get('series') or x.get('title'), 'episode': _ep, 'user': x.get('user'), 'paused': bool(x.get('paused')),
                      'progress': number(x.get('progress'))}
        widget_media = {'streams': len(_np), 'now_playing': _first}
    widget_updates = None
    try:
        import update_proxy, threading as _th
        _box = {}
        def _get():
            try: _box['b'] = update_proxy.status()
            except Exception: pass
        _w = _th.Thread(target=_get, daemon=True); _w.start(); _w.join(2.5)
        _items = obj(_box.get('b')).get('items')
        if isinstance(_items, list):
            widget_updates = {'pending': sum(1 for i in _items if isinstance(i, dict) and i.get('state') == 'pending'),
                              'checked_at': obj(_box.get('b')).get('checked_at')}
    except Exception:
        pass
"""


def patch_widget_more(source):
    """Add storage, network/DNS, now playing and pending updates to /api/widget for the status-first widget (app 1.10)."""
    marker = '# HOMELAB_WIDGET_MORE_V1'
    if marker in source:
        return source
    anchor = "    return {'dns': widget_dns, 'status': 'attention' if problems else 'all_up',"
    if source.count(anchor) != 1:
        raise ValueError('widget summary shape changed; extra widget blocks not added')
    source = source.replace(anchor, WIDGET_MORE + "    return {'storage': widget_storage, 'network': widget_network, 'media': widget_media, 'updates': widget_updates, "
                            "'dns': widget_dns, 'status': 'attention' if problems else 'all_up',") + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_widget_model_label(source):
    """Add pc.model_label and ai_paused to /api/widget (spec v1.11 item A). The display names come from
    model-names.json (build.mjs writes it from src/catalog.mjs, the same map the page renders), so the Android
    app shows exactly what the page shows; an unknown id falls back to the id itself. ai_paused is the manual
    pause state, one cheap read of ai_monitor. Idempotent."""
    marker = '# HOMELAB_WIDGET_MODEL_V1'
    if marker in source:
        return source
    anchor = "    return {'storage': widget_storage,"
    if source.count(anchor) != 1:
        raise ValueError('widget summary shape changed; model label not added')
    block = (
        "    # Model display name + AI pause state for the Android widget (spec v1.11 item A).\n"
        "    try:\n"
        "        import json as _json\n"
        "        _mn = _json.load(open('/opt/homelab-dashboard/model-names.json', encoding='utf-8'))\n"
        "        if not isinstance(_mn, dict): _mn = {}\n"
        "    except Exception:\n"
        "        _mn = {}\n"
        "    _mid = pc.get('model') if isinstance(pc, dict) else None\n"
        "    pc['model_label'] = (_mn.get(_mid) if isinstance(_mid, str) else None) or _mid\n"
        "    try:\n"
        "        import ai_monitor as _aim_pause\n"
        "        widget_ai_paused = _aim_pause.pause_snapshot().get('manual_paused') is True\n"
        "    except Exception:\n"
        "        widget_ai_paused = None\n"
    )
    source = source.replace(anchor, block + anchor, 1)
    source = source.replace("    return {'storage'", "    return {'ai_paused': widget_ai_paused, 'storage'", 1)
    compile(source, '<dashboard>', 'exec')
    return source + '\n' + marker + '\n'


def patch_wireguard_lxc117(source):
    """WireGuard moved from VM 107 to LXC 117 (Nov 2026). The service probe follows the container, and VM 107 stays accepted while it exists as the stopped rollback copy."""
    marker = '# HOMELAB_WG_LXC117_V1'
    if marker in source:
        return source
    old = "wg_vm_up = any((g.get('vmid') == 107 and g.get('online')"
    new = "wg_vm_up = any((g.get('vmid') in (117, 107) and g.get('online')"
    if source.count(old) == 1:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise ValueError('wireguard probe shape changed; LXC 117 probe not applied')
    source = source.replace("('WireGuard Gateway', 'VM 107',", "('WireGuard Gateway', 'LXC 117',")
    compile(source, '<dashboard>', 'exec')
    return source + '\n' + marker + '\n'


def patch_network_map_rows(source):
    """Network map wording and hosts (spec 11 Nov 2026). The router is the Flint 3 (the GL-BE9300
    name was the vendor label, not the product), the hypervisor row is Proxmox VE 9, and the WireGuard
    row loses its syslog link (LXC 117 has no web page of its own). The Gaming PC (.12), the Caddy
    proxy (.20, LXC 115) and Roam 6 (.22, living-room Wi-Fi) join the map. The new rows have no TCP
    probe of their own, so their check is False and 'online' comes from the ARP scan fallback
    (ip in active_ips); the PC then reads offline while it sleeps, which is correct. The octet loop
    is kept in address order, so pi (key 255, address .21) sits between .20 and .22 instead of last.
    Idempotent: a second run changes nothing."""
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix')
    found = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == 'known':
                assert isinstance(node.value, ast.Dict)
                keys = [getattr(k, 'value', None) for k in node.value.keys]

                def set_field(octet, index, value):
                    i = keys.index(octet)
                    row = node.value.values[i]
                    assert isinstance(row, ast.Tuple) and len(row.elts) == 4, octet
                    row.elts[index] = ast.fix_missing_locations(expression(value))

                set_field(1, 0, "'Flint 3'")
                set_field(3, 0, "'Proxmox VE 9'")
                set_field(30, 2, "None")
                for octet, row in ((12, "('Gaming PC', 'RTX 5070 Ti', None, False)"),
                                   (20, "('Caddy proxy', 'LXC 115', 'https://proxy.lan', False)"),
                                   (22, "('Roam 6', 'Living-room Wi-Fi', 'http://192.168.0.22', False)")):
                    if octet not in keys:
                        node.value.keys.append(ast.Constant(octet))
                        node.value.values.append(ast.fix_missing_locations(expression(row)))
                        keys.append(octet)
                found.add(name)
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == 'i' and isinstance(node.iter, ast.List):
            elts, nums = node.iter.elts, [v.value for v in node.iter.elts if isinstance(v, ast.Constant)]
            address = {n: n for n in nums}
            for stmt in node.body:
                if (isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id == 'ip'):
                    value = stmt.value
                    while isinstance(value, ast.IfExp):
                        test = value.test
                        if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == 'i'
                                and isinstance(test.ops[0], ast.Eq)
                                and isinstance(test.comparators[0], ast.Constant) and isinstance(test.comparators[0].value, int)
                                and isinstance(value.body, ast.Constant)):
                            key = test.comparators[0].value
                            address[key] = int(str(value.body.value).rsplit('.', 1)[1])
                        value = value.orelse
            for octet in (12, 20, 22):
                if octet not in nums:
                    elts.append(ast.Constant(octet))
                    nums.append(octet)
                    address[octet] = octet
            elts.sort(key=lambda v: address.get(getattr(v, 'value', None), getattr(v, 'value', None)))
            found.add('matrix')
    assert found == {'known', 'matrix'}, found
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn)) + '\n']
    compile(''.join(lines), '<dashboard>', 'exec')
    return ''.join(lines)


def patch_gaming_pc_probe(source):
    """Audit #2 B9 (27 Nov 2026): the Network map read the Gaming PC (.12) offline while the PC was awake.
    The row shipped with a hardcoded False and 'online' came only from the ARP scan, which Windows does not
    answer. Wire a real probe instead: TCP 9835, the PC's GPU metrics exporter (always on while the PC is awake,
    firewall open to .2 only). Not TCP 22: every bare connect writes a line to the PC's OpenSSH log (Claude review). The engine ports (basalt) and ai.pc are engine-derived and read offline whenever the
    PC is up with every engine stopped, so they stay out of this row. Depends on patch_network_map_rows
    (the .12 row must exist). Idempotent: a second run changes nothing."""
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'poll_network_and_matrix')
    found = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == 'port_targets':
                assert isinstance(node.value, ast.Dict)
                if 'pc_exporter' not in [getattr(k, 'value', None) for k in node.value.keys]:
                    node.value.keys.append(ast.Constant('pc_exporter'))
                    node.value.values.append(ast.fix_missing_locations(expression("('192.168.0.12', 9835)")))
                found.add(name)
            elif name == 'known':
                assert isinstance(node.value, ast.Dict)
                keys = [getattr(k, 'value', None) for k in node.value.keys]
                assert 12 in keys, 'patch_network_map_rows must add the .12 row first'
                row = node.value.values[keys.index(12)]
                assert isinstance(row, ast.Tuple) and len(row.elts) == 4
                row.elts[3] = ast.fix_missing_locations(expression("checks.get('pc_exporter', False)"))
                found.add(name)
    assert found == {'port_targets', 'known'}, found
    lines = source.splitlines(keepends=True)
    lines[fn.lineno-1:fn.end_lineno] = [ast.unparse(ast.fix_missing_locations(fn)) + '\n']
    compile(''.join(lines), '<dashboard>', 'exec')
    return ''.join(lines)


STATIC_ASSETS_ROUTE = r'''        elif self.path.startswith("/static/app."):
            m = re.fullmatch(r"/static/app\.([a-f0-9]{12})\.(js|css)", self.path)
            if not m:
                self.send_error(404, "Not Found")
                return
            static_dir = os.environ.get("HOMELAB_STATIC_DIR", "/opt/homelab-dashboard/static")
            fpath = os.path.join(static_dir, "app.%s.%s" % (m.group(1), m.group(2)))
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    body = f.read()
                self._dashboard_send(body, "application/javascript; charset=utf-8" if m.group(2) == "js" else "text/css; charset=utf-8",
                                     "public, max-age=31536000, immutable", _dashboard_etag(body))
                return
            self.send_error(404, "Not Found")
            return
'''


def patch_static_assets(source):
    """Serve the hashed build bundles (static/app.<hash>.js / .css) from /opt/homelab-dashboard/static/ with a
    strict allowlist (anything else under /static/app. is a 404, traversal included) and immutable caching, so
    repeat GET / transfers only the small telemetry HTML. Applied after patch_fonts (the fonts route keeps its
    place ahead of the react bundles). Idempotent."""
    marker = '# HOMELAB_STATIC_ASSETS_V1'
    if marker in source:
        return source
    target = '        elif self.path in ("/static/react.js", "/static/react-dom.js"):\n'
    if source.count(target) != 1:
        raise ValueError('static file route shape changed; static-assets patch not applied')
    source = source.replace(target, marker + '\n' + STATIC_ASSETS_ROUTE + target, 1)
    compile(source, '<dashboard>', 'exec')
    return source


# Gzip decision for _dashboard_send (Spec 1, Part C): the client must actually accept gzip (a bare substring
# check misfires on 'gzip;q=0' and 'x-notgzip'), and the payload must be at least 256 bytes - tiny JSON gets
# LARGER when gzipped (/api/downloads 13 to 33 B, /api/ai/queue 46 to 62 B).
_GZIP_V2_BLOCK = (
    "        _ae = self.headers.get('Accept-Encoding', '')\n"
    "        _accepts_gzip = False\n"
    "        for _part in _ae.split(','):\n"
    "            _bits = [_b.strip() for _b in _part.split(';')]\n"
    "            if _bits[0].lower() != 'gzip':\n"
    "                continue\n"
    "            _q = 1.0\n"
    "            for _b in _bits[1:]:\n"
    "                if _b.startswith('q='):\n"
    "                    try:\n"
    "                        _q = float(_b[2:])\n"
    "                    except ValueError:\n"
    "                        _q = 0.0\n"
    "            if _q > 0:\n"
    "                _accepts_gzip = True\n"
    "        gz = _accepts_gzip and len(body) >= 256 and not content_type.startswith(('font/woff2', 'image/'))\n"
)
# What V1 (deployed before 19 Nov 2026) wrote: gzip every JSON/HTML payload, substring header check.
_GZIP_V1_BLOCK = (
    "        gz = 'gzip' in self.headers.get('Accept-Encoding', '').lower() and "
    "not content_type.startswith(('font/woff2', 'image/')) and "
    "(len(body) > 1024 or (len(body) > 0 and ('json' in content_type or 'text/html' in content_type)))\n"
)

def patch_gzip_json(source):
    """Gzip JSON responses and index.html when the client accepts it and the payload is at least 256 bytes.
    Extends _dashboard_send to accept an optional status code, then routes the core server's raw JSON replies
    (/api/telemetry, /api/widget, /api/ai/live, /api/ai/queue, and POST action JSON replies) through it.
    V2 (19 Nov 2026) replaces V1's gzip-everything with the 256-byte threshold and a real Accept-Encoding parse.
    A live V1 source is upgraded in place."""
    marker = '# HOMELAB_GZIP_JSON_V2'
    if marker in source:
        return source
    if '# HOMELAB_GZIP_JSON_V1' in source:
        if source.count(_GZIP_V1_BLOCK) != 1:
            raise ValueError('v1 gzip expression drifted; gzip-json patch not applied')
        source = source.replace(_GZIP_V1_BLOCK, _GZIP_V2_BLOCK, 1)
        source = source.replace('# HOMELAB_GZIP_JSON_V1', marker, 1)
        compile(source, '<dashboard>', 'exec')
        return source
    old_sig = '    def _dashboard_send(self, body, content_type, cache_control, etag=None):\n'
    old_gz = "        gz = 'gzip' in self.headers.get('Accept-Encoding', '') and len(body) > 1024\n"
    old_resp = '        self.send_response(200)\n'
    if source.count(old_sig) != 1 or source.count(old_gz) != 1:
        raise ValueError('dashboard send helper shape changed; gzip-json patch not applied')
    new_sig = '    def _dashboard_send(self, body, content_type, cache_control, etag=None, status=200):\n'
    source = source.replace(old_sig, new_sig, 1).replace(old_gz, _GZIP_V2_BLOCK, 1)
    # Replace only the send_response(200) inside _dashboard_send
    idx = source.index(new_sig)
    end = source.find('\n    def ', idx + len(new_sig))
    if end == -1:
        end = len(source)
    send_block = source[idx:end]
    if send_block.count(old_resp) != 1:
        raise ValueError('dashboard send status shape changed; gzip-json patch not applied')
    source = source[:idx] + send_block.replace(old_resp, '        self.send_response(status)\n', 1) + source[end:]

    # Route GET /api/telemetry (required) plus /api/widget, /api/ai/live, /api/ai/queue through _dashboard_send.
    telem_old = (
        '            self.send_response(200)\n'
        '            self.send_header("Content-Type", "application/json")\n'
        '            self.send_header("Cache-Control", "no-store")\n'
        '            self.end_headers()\n'
        '            self.wfile.write(payload)\n'
    )
    if source.count(telem_old) != 1:
        raise ValueError('telemetry route shape changed; gzip-json patch not applied')
    source = source.replace(telem_old, '            self._dashboard_send(payload, "application/json", "no-store")\n', 1)

    body_json_old = (
        '            self.send_response(200)\n'
        '            self.send_header("Content-Type", "application/json")\n'
        '            self.send_header("Cache-Control", "no-store")\n'
        '            self.end_headers()\n'
        '            self.wfile.write(body)\n'
    )
    source = source.replace(body_json_old, '            self._dashboard_send(body, "application/json", "no-store")\n')

    # Route POST action JSON replies and action-guard 403 replies through gzip-aware senders (when present).
    for old_post, new_post in (
        (
            '    raw = json.dumps({\'ok\': False, \'error\': message}).encode(\'utf-8\')\n'
            '    handler.send_response(code)\n'
            '    handler.send_header(\'Content-Type\', \'application/json\')\n'
            '    handler.send_header(\'Content-Length\', str(len(raw)))\n'
            '    handler.end_headers()\n'
            '    handler.wfile.write(raw)\n',
            '    qwen_proxy.send_json(handler, code, {\'ok\': False, \'error\': message})\n',
        ),
        (
            '            self.send_response(200 if body["ok"] else 400)\n'
            '            self.send_header("Content-Type", "application/json")\n'
            '            self.send_header("Content-Length", str(len(raw)))\n'
            '            self.end_headers()\n'
            '            self.wfile.write(raw)\n',
            '            self._dashboard_send(raw, "application/json", "no-store", status=200 if body["ok"] else 400)\n',
        ),
        (
            '                self.send_response(400)\n'
            '                self.send_header("Content-Type", "application/json")\n'
            '                self.send_header("Content-Length", str(len(raw)))\n'
            '                self.end_headers()\n'
            '                self.wfile.write(raw)\n',
            '                self._dashboard_send(raw, "application/json", "no-store", status=400)\n',
        ),
        (
            '            self.send_response(200)\n'
            '            self.send_header("Content-Type", "application/json")\n'
            '            self.end_headers()\n'
            '            self.wfile.write(payload)\n',
            '            self._dashboard_send(payload, "application/json", "no-store")\n',
        ),
    ):
        source = source.replace(old_post, new_post)

    source = source + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_storage_sections(source):
    """Allow GET /api/storage?sections=disks,network,... so each dashboard view only polls the sections it renders."""
    marker = '# HOMELAB_STORAGE_SECTIONS_V1'
    if marker in source:
        return source
    old = (
        '        if parsed.path == "/api/storage":\n'
        '            try:\n'
        '                window = int(urllib.parse.parse_qs(parsed.query).get("window", ["3600"])[0])\n'
        '            except ValueError:\n'
        '                self.send_error(400, "Invalid history window")\n'
        '                return\n'
        '            try:\n'
        '                body = storage_monitor.cached_snapshot(window)\n'
    )
    new = (
        '        if parsed.path == "/api/storage":\n'
        '            qs = urllib.parse.parse_qs(parsed.query)\n'
        '            try:\n'
        '                window = int(qs.get("window", ["3600"])[0])\n'
        '                sections = storage_monitor.parse_sections(qs.get("sections", [""])[0])\n'
        '            except ValueError:\n'
        '                self.send_error(400, "Invalid storage query")\n'
        '                return\n'
        '            try:\n'
        '                body = storage_monitor.cached_snapshot(window, sections=sections)\n'
    )
    if source.count(old) != 1:
        raise ValueError('storage route shape changed; storage-sections patch not applied')
    source = source.replace(old, new, 1) + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_audit_fixes(source):
    """Idempotent upgrade for already-deployed servers (adversarial audit 2026-11-18):
    1) Thread-safe 16-entry _DASHBOARD_GZIP cache + skip double-gzipping font/woff2 and image/*;
    2) Guard malformed IPv6 Host headers ('Host: [abc') in _dashboard_host_ok;
    3) Reject malformed JSON on POST /api/action/pihole-toggle with 400 instead of defaulting to {};
    4) Use cached recovery projection in /api/widget and recognize the loaded Basalt servers ('flash', 'ink').

    Anchor rule (fix 20 Nov 2026): each replacement only runs when its old anchor is there. A fix already in
    place is recognized by its own text or by a known newer form (for example the gzip rule now ships as
    _GZIP_V2_BLOCK). A fix whose feature is absent from this source (no _dashboard_host_ok, no pihole-toggle
    route) is skipped. Everything else raises ValueError naming the fix, BEFORE the marker is written: the old
    code replaced nothing, appended the marker anyway, and the fix could then never apply on a later deploy.
    The marker gate stays, because deploy re-patches the live source, where HOMELAB_HTTP_HYGIENE_V1 has already
    rewritten the gzip condition this patch writes."""
    marker = '# HOMELAB_AUDIT_FIXES_V1'
    if marker in source:
        return source
    old_gzip = (
        "_DASHBOARD_GZIP = {}\n\n"
        "def _dashboard_gzip(body, etag=None):\n"
        "    import gzip\n"
        "    if etag is None:\n"
        "        return gzip.compress(body, compresslevel=6, mtime=0)\n"
        "    if etag not in _DASHBOARD_GZIP:\n"
        "        _DASHBOARD_GZIP.clear()\n"
        "        _DASHBOARD_GZIP[etag] = gzip.compress(body, compresslevel=9, mtime=0)\n"
        "    return _DASHBOARD_GZIP[etag]\n"
    )
    new_gzip = (
        "_DASHBOARD_GZIP = {}\n"
        "_DASHBOARD_GZIP_LOCK = __import__('threading').Lock()\n\n"
        "def _dashboard_gzip(body, etag=None):\n"
        "    import gzip\n"
        "    if etag is None:\n"
        "        return gzip.compress(body, compresslevel=6, mtime=0)\n"
        "    with _DASHBOARD_GZIP_LOCK:\n"
        "        hit = _DASHBOARD_GZIP.get(etag)\n"
        "        if hit is not None:\n"
        "            return hit\n"
        "    comp = gzip.compress(body, compresslevel=9, mtime=0)\n"
        "    with _DASHBOARD_GZIP_LOCK:\n"
        "        if len(_DASHBOARD_GZIP) >= 16:\n"
        "            _DASHBOARD_GZIP.clear()\n"
        "        _DASHBOARD_GZIP[etag] = comp\n"
        "        return comp\n"
    )
    old_gz_cond = (
        "        gz = 'gzip' in self.headers.get('Accept-Encoding', '').lower() and "
        "(len(body) > 1024 or (len(body) > 0 and ('json' in content_type or 'text/html' in content_type)))\n"
    )
    new_gz_cond = (
        "        gz = 'gzip' in self.headers.get('Accept-Encoding', '').lower() and "
        "not content_type.startswith(('font/woff2', 'image/')) and "
        "(len(body) > 1024 or (len(body) > 0 and ('json' in content_type or 'text/html' in content_type)))\n"
    )
    old_host = "    host = host[1:host.index(']')] if host.startswith('[') else host.rsplit(':', 1)[0] if host.count(':') == 1 else host\n"
    new_host = (
        "    if host.startswith('['):\n"
        "        if ']' not in host:\n"
        "            return False\n"
        "        host = host[1:host.index(']')]\n"
        "    elif host.count(':') == 1:\n"
        "        host = host.rsplit(':', 1)[0]\n"
    )
    old_pihole = (
        '            try:\n'
        '                req_data = json.loads(raw)\n'
        '            except Exception:\n'
        '                req_data = {}\n'
        '            if not qwen_proxy.pihole_toggle_body_ok(req_data):\n'
    )
    new_pihole = (
        '            try:\n'
        '                req_data = json.loads(raw)\n'
        '            except Exception:\n'
        '                req_data = None\n'
        '            if not qwen_proxy.pihole_toggle_body_ok(req_data):\n'
    )
    old_widget_snap = "        latest = obj(obj(obj(storage_monitor.snapshot(60).get('activity')).get('recovery')).get('backup')).get('latest')\n"
    new_widget_snap = (
        "        _cs = getattr(storage_monitor, 'cached_snapshot', None)\n"
        "        _snap = json.loads(_cs(3600, sections='recovery')) if callable(_cs) else storage_monitor.snapshot(60)\n"
        "        latest = obj(obj(obj(_snap.get('activity')).get('recovery')).get('backup')).get('latest')\n"
    )
    old_widget_basalt = (
        "        _st = obj(_aim.snapshot().get('strata'))\n"
        "        if pc['state'] == 'idle' and fresh_src(_st) and _st.get('loaded') is True:\n"
        "            pc['state'], pc['model'] = 'model_loaded', str(_st.get('model') or 'strata')\n"
    )
    new_widget_basalt = (
        "        _ais = _aim.snapshot()\n"
        "        for _ek in ('qwen4', 'flash', 'nemo', 'glimmer'):\n"
        "            _st = obj(_ais.get(_ek))\n"
        "            if pc['state'] == 'idle' and fresh_src(_st) and _st.get('loaded') is True:\n"
        "                pc['state'], pc['model'] = 'model_loaded', str(_st.get('model') or _ek)\n"
        "                break\n"
    )
    # The ink-only form is a completed fix: patch_widget_basalt_flash turns it into the flash+ink form earlier in the
    # chain, and a source patched before that patch exists may still carry it. Neither is drift.
    ink_only_widget_basalt = new_widget_basalt.replace(WIDGET_BASALT_ENGINES.strip() + '\n', WIDGET_BASALT_INK_ONLY)
    # (name, old anchor, new text, texts proving the fix is already in place, text proving the feature exists)
    audit_fixes = (
        ('gzip cache', old_gzip, new_gzip, (new_gzip, '_DASHBOARD_GZIP_LOCK'), '_DASHBOARD_GZIP = {}'),
        ('gzip cache content-type skip', old_gz_cond, new_gz_cond,
         (new_gz_cond, _GZIP_V1_BLOCK, _GZIP_V2_BLOCK), "gz = 'gzip' in "),
        ('IPv6 Host guard', old_host, new_host, (new_host,), "handler.headers.get('Host')"),
        ('pihole-toggle bad JSON', old_pihole, new_pihole,
         (new_pihole, 'req_data = None'), '/api/action/pihole-toggle'),
        ('widget cached recovery', old_widget_snap, new_widget_snap,
         (new_widget_snap, "sections='recovery'"), 'storage_monitor.snapshot('),
        ('Basalt engine state', old_widget_basalt, new_widget_basalt,
         (new_widget_basalt, ink_only_widget_basalt), '_aim.snapshot()'),
    )
    for name, old, new, already, feature in audit_fixes:
        if any(text in source for text in already):
            continue                      # applied by this patch earlier, or by a newer patch
        if feature not in source:
            continue                      # this source does not have the feature the fix upgrades
        if old not in source:
            raise ValueError(f'audit fix: {name} anchor not found')
        source = source.replace(old, new, 1)

    # Reached only when every fix was applied, or was already present in an accepted form.
    source = source + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_http_hygiene(source):
    """SPEC 2026-11-19 Part C: one gzip rule for every response the page serves. _dashboard_send now reuses the
    qwen_proxy Accept-Encoding parser (gzip;q=0 is refused, not 'gzip in header') and the 256-byte threshold,
    because gzipping smaller JSON/HTML bodies makes them LARGER (e.g. /api/downloads 13 B -> 33 B). Applied
    after patch_gzip_json + patch_audit_fixes, which shape the line this replaces. Idempotent."""
    marker = '# HOMELAB_HTTP_HYGIENE_V1'
    if marker in source:
        return source
    new = ("        import qwen_proxy as _qp\n"
           "        gz = _qp.accepts_gzip_header(self.headers.get('Accept-Encoding', '')) and "
           "not content_type.startswith(('font/woff2', 'image/')) and len(body) >= 256\n")
    if source.count(_GZIP_V1_BLOCK) == 1:
        source = source.replace(_GZIP_V1_BLOCK, new, 1)
    elif source.count(_GZIP_V2_BLOCK) == 1:
        source = source.replace(_GZIP_V2_BLOCK, new, 1)
    else:
        raise ValueError('dashboard send gzip rule changed; http-hygiene patch not applied')
    source = source + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


GLANCES_MARKER = '# HOMELAB_GLANCES_V5'
GLANCES_HELPER = '''
def _dashboard_glances(value):
    # Glances 5 (Unraid plugin upgrade, 7 Dec 2026) wraps the fs, containers and sensors plugins
    # as {'data': [...]}; Glances 4 returned a bare list.
    return value['data'] if isinstance(value, dict) and isinstance(value.get('data'), list) else value
'''


def patch_glances_v5(source):
    """Unraid's Glances moved to API v5 (7 Dec 2026): every /api/4/* endpoint became /api/5/*, and fs,
    containers and sensors now arrive wrapped in {'data': [...]}. poll_unraid_and_scrutiny still polled
    v4, got 404s, and the Unraid card showed 'Source poll failed' with no last successful read.
    Proxmox (.3) is still on Glances 4 and its URLs are untouched. Idempotent."""
    import re
    if GLANCES_MARKER in source:
        return source
    v4 = "192.168.0.4:61208/api/4/"
    if source.count(v4) != 7:
        raise ValueError('Expected 7 Unraid Glances v4 fetches, found %d' % source.count(v4))
    source = source.replace(v4, "192.168.0.4:61208/api/5/")
    wrapped = re.compile(r"(fs|cons|sens) = (fetch_json\('http://192\.168\.0\.4:61208/api/5/(?:fs|containers|sensors)'(?:, timeout=1\.5)?\))")
    if len(wrapped.findall(source)) != 3:
        raise ValueError('Expected the fs, containers and sensors fetches to wrap')
    source = wrapped.sub(lambda m: m.group(1) + ' = _dashboard_glances(' + m.group(2) + ')', source)
    lines = source.splitlines(keepends=True)
    tree = ast.parse(source)
    insertion = next(n.lineno for n in tree.body if isinstance(n, ast.FunctionDef))
    lines[insertion - 1:insertion - 1] = [GLANCES_MARKER + '\n' + GLANCES_HELPER + '\n']
    result = ''.join(lines)
    compile(result, '<dashboard>', 'exec')
    return result


def patch_unraid_uptime(source):
    """Glances 5 returns /uptime as {'seconds': N}, not a string, so the Unraid card's uptime fell back to
    the literal 'Online' and showed 'up Online'. Format the seconds the same way Proxmox's uptime is
    formatted ('5d 4h'). String and missing-uptime behaviour is unchanged. Idempotent."""
    marker = '# HOMELAB_UNRAID_UPTIME_V1'
    if marker in source:
        return source
    old = "compact_uptime(uptime if isinstance(uptime, str) else 'Online')"
    if source.count(old) != 1:
        raise ValueError('Expected one Unraid uptime mapping, found %d' % source.count(old))
    source = source.replace(old, "(format_seconds_uptime(uptime['seconds']) if isinstance(uptime, dict) and uptime.get('seconds') else compact_uptime(uptime if isinstance(uptime, str) else 'Online'))")
    source = source + '\n' + marker + '\n'
    compile(source, '<dashboard>', 'exec')
    return source


def patch_iptv(source):
    """GET /api/iptv: background-collected IPTV recorder (strict allowlist) and app build-progress snapshot.
    Never calls the recorder or Proxmox on the request path; iptv_monitor owns its own background thread."""
    marker = '# HOMELAB_IPTV_V1'
    route_at_marker = '        if self.path.startswith("/api/telemetry"):'
    if marker in source:
        return source
    route = (
        '        if self.path == "/api/iptv":\n'
        '            import iptv_monitor\n'
        '            body = json.dumps(iptv_monitor.get_status()).encode("utf-8")\n'
        '            self.send_response(200)\n'
        '            self.send_header("Content-Type", "application/json")\n'
        '            self.send_header("Cache-Control", "no-store")\n'
        '            self.end_headers()\n'
        '            self.wfile.write(body)\n'
        '            return\n'
    )
    route_at = route_at_marker + chr(10)
    if source.count(route_at) != 1:
        raise ValueError('dashboard handler shape changed; iptv patch not applied')
    source = source.replace(route_at, route + marker + '\n' + route_at, 1)
    compile(source, '<dashboard>', 'exec')
    if marker + '\n' + route_at not in source:
        raise ValueError('iptv patch must leave the telemetry route uncommented')
    return source
