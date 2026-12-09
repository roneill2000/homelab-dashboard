"""Dashboard-only proxy. Broker credentials never enter browser responses."""
import gzip
import json
import re
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

CONFIG=Path('/etc/homelab-dashboard/qwen.json')
HOSTS={'192.168.0.2','192.168.0.2:80','127.0.0.1','localhost','home.lan','homepage.lan'}
# A question plus this browser tab's chat history must stay bounded on the way to the broker (spec item 11): the
# page caps the history it sends at 10,000 characters, this proxy keeps a hard 32 KiB cap on the whole body.
BODY_LIMIT=32768
HISTORY_MAX=20
HISTORY_Q_MAX=3000
HISTORY_A_MAX=6000

# One body cap for every state-changing request (spec 18 Nov 2026, RT-24/RT-34): checked from
# Content-Length before the body is read and before any action runs. Endpoints that read a body keep
# their existing stricter cap where they have one (Ask/chat keeps 32 KiB); the default is 16 KiB;
# endpoints that take no body get 1 KiB, above which a body is junk, not ignored fields.
ACTION_BODY_LIMIT=16384
NOBODY_BODY_LIMIT=1024
ACTION_BODY_CAPS={
    '/api/qwen': BODY_LIMIT,                       # Ask/chat keeps its existing 32 KiB cap
    '/api/downloads': 8192,
    '/api/debrid': 8192,
    '/api/action/download': 8192,
    '/api/updates': 256,
    '/api/action/maintenance': 256,
    '/api/action/sleep-pc': 256,
    '/api/action/ai-pause': 256,
    '/api/action/ai-unload': NOBODY_BODY_LIMIT,
    '/api/action/ai-queue-release': 512,
    '/api/action/nightly-fine': 4096,
    '/api/action/nightly-fine-remove': 4096,
    '/api/action/syslog-clear': NOBODY_BODY_LIMIT,
    '/api/action/wake-pc': NOBODY_BODY_LIMIT,
}


def accepts_gzip_header(ae):
    """True when the Accept-Encoding list names gzip with a quality above zero. Handles comma-separated
    encodings, rejects gzip;q=0 / gzip;q=0.0 and a malformed q, and ignores unrelated encodings (the old
    substring check answered True for 'x-notgzip')."""
    for part in str(ae or '').split(','):
        params = [p.strip() for p in part.split(';')]
        if not params or params[0].lower() != 'gzip':
            continue
        quality = 1.0
        for param in params[1:]:
            if param.startswith('q='):
                try:
                    quality = float(param[2:])
                except ValueError:
                    return False
        if quality > 0:
            return True
    return False


def accepts_gzip(handler):
    hdrs = getattr(handler, 'headers', None) or {}
    ae = hdrs.get('Accept-Encoding', '') or hdrs.get('accept-encoding', '')
    return accepts_gzip_header(ae)


def send_json(handler, code, data, cache_control='no-store'):
    raw = bytes(data) if isinstance(data, (bytes, bytearray)) else json.dumps(data).encode('utf-8')
    # 256-byte floor (SPEC 2026-11-19 Part C): below it gzip makes tiny JSON larger (13 B -> 33 B).
    gz = accepts_gzip(handler) and len(raw) >= 256
    if gz:
        raw = gzip.compress(raw, compresslevel=6, mtime=0)
    handler.send_response(code)
    handler.send_header('Content-Type', 'application/json')
    # Security headers on every proxy reply, not just the page (SPEC 2026-11-19 Part C).
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.send_header('X-Frame-Options', 'DENY')
    if cache_control:
        handler.send_header('Cache-Control', cache_control)
    handler.send_header('Vary', 'Accept-Encoding')
    if gz:
        handler.send_header('Content-Encoding', 'gzip')
    handler.send_header('Content-Length', str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def check_action_body(handler):
    """The shared body cap for state-changing requests: 400 on a missing or non-integer
    Content-Length (or a negative one), 413 over the per-path cap. The reply is sent here, so a
    refused request never reads the body or reaches the action; True means the length is a
    non-negative integer within the cap."""
    path=urllib.parse.urlparse(handler.path).path
    limit=ACTION_BODY_CAPS.get(path, ACTION_BODY_LIMIT)
    raw=handler.headers.get('Content-Length')
    code=message=None
    if raw is None:
        code, message = 400, 'Invalid request body.'
    else:
        try:
            length=int(raw)
        except ValueError:
            code, message = 400, 'Invalid request body.'
        else:
            if length<0:
                code, message = 400, 'Invalid request body.'
            elif length>limit:
                code, message = 413, 'Request body too large.'
    if code is None:
        return True
    send_json(handler, code, {'ok': False, 'error': message})
    return False


# The broker's own release endpoint (same LXC, loopback only): an empty body releases a done/waiting holder,
# {"session": key} releases that holder. The dashboard never talks to :8000 directly - this is the one door.
BROKER_RELEASE_URL = 'http://127.0.0.1:8000/queue/release'


def queue_release(body):
    """Validate and forward a GPU-lease release to the broker. Returns (code, payload) - the broker's own
    answers pass through: 200 {released, was, now_holder}, 409 holder mid-turn, 502 when the broker is down.
    Body rules: JSON object; session (if present, non-null) a non-empty string <= 128 chars; force (if present)
    a bool; force=true requires session (a stale tap must not kill a different session that took the GPU
    meanwhile)."""
    try:
        data = json.loads(body) if body else {}
    except (ValueError, AttributeError):
        return 400, dict(ok=False, error='Body must be a JSON object: {} or {"session": key, "force": true}.')
    if not isinstance(data, dict):
        return 400, dict(ok=False, error='Body must be a JSON object: {} or {"session": key, "force": true}.')
    session = data.get('session')
    if session is not None and (not isinstance(session, str) or not session or len(session) > 128):
        return 400, dict(ok=False, error='session must be a string of at most 128 characters.')
    force = data.get('force')
    if force is not None and not isinstance(force, bool):
        return 400, dict(ok=False, error='force must be true or false.')
    if force and not session:
        return 400, dict(ok=False, error='force requires the session key to release.')
    request = urllib.request.Request(BROKER_RELEASE_URL, data=json.dumps({'session': session}).encode() if session else b'{}',
                                     method='POST', headers={'Content-Type': 'application/json',
                                                              'X-Dashboard-Action': '1', 'Host': '127.0.0.1'})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read(65536)
            return 200, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read(2048)
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, dict(ok=False, error='The GPU broker refused the release.')
    except Exception:
        return 502, dict(ok=False, error='The GPU broker is not reachable.')


def pihole_toggle_body_ok(payload):
    """The pihole-toggle body, strictly: the handler reads only enable (a bool) and timer (an int,
    not a bool). Unknown fields are ignored; non-object JSON or a wrong type is a 400."""
    if not isinstance(payload,dict):
        return False
    if 'enable' in payload and not isinstance(payload['enable'],bool):
        return False
    timer=payload.get('timer',300)
    return isinstance(timer,int) and not isinstance(timer,bool)


def same_origin(handler,header):
    # A custom header requires CORS preflight; no cross-origin CORS is allowed.
    host=handler.headers.get('Host','');origin=handler.headers.get('Origin')
    # A loopback Host only from a loopback socket (spec 18 Nov 2026, RT-24/RT-34): a LAN client can
    # send Host: localhost from anywhere, so the socket peer must agree with the loopback Host.
    name=host.rsplit(':',1)[0] if host.count(':')==1 and host.rsplit(':',1)[1].isdigit() else host
    if name in ('localhost','127.0.0.1') and handler.client_address[0] not in ('127.0.0.1','::1'):
        return False
    return handler.headers.get(header)=='1' and host in HOSTS and (origin is None or origin in ('http://'+host,'https://'+host))


def handle(handler,post=False):
    if urllib.parse.urlparse(handler.path).path!='/api/qwen':return False
    def reply(code,data):
        send_json(handler,code,data)
    body=None
    if post:
        if not same_origin(handler,'X-Qwen-Request'):
            reply(403,dict(status='failed',error='Use the homepage to submit a question.'));return True
        if not check_action_body(handler):return True
        try:
            length=int(handler.headers.get('Content-Length','0'))
            if not 0<length<=BODY_LIMIT:raise ValueError()
            handler.connection.settimeout(5)
            data=json.loads(handler.rfile.read(length))
            prompt=data.get('prompt') if isinstance(data,dict) else None
            if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>3000:raise ValueError()
            target=data.get('target','a310')
            if not isinstance(target,str) or not re.match(r'^(a310|a310-12b|auto|pc|pc:[a-z0-9][a-z0-9.\-]{0,63})$',target):raise ValueError()
            homelab=data.get('homelab',False)
            if not isinstance(homelab,bool):raise ValueError()
            # Chat history is passed through unchanged (the broker scrubs it); only its shape is checked here, and
            # only question and answer text travels, never any model reasoning.
            history=data.get('history',[])
            if not isinstance(history,list) or len(history)>HISTORY_MAX:raise ValueError()
            turns=[]
            for turn in history:
                if not isinstance(turn,dict):raise ValueError()
                q,a=turn.get('q'),turn.get('a')
                if not isinstance(q,str) or not isinstance(a,str) or len(q)>HISTORY_Q_MAX or len(a)>HISTORY_A_MAX:raise ValueError()
                turns.append({'q':q,'a':a})
            body=json.dumps({'prompt':prompt,'target':target,'homelab':homelab,'history':turns}).encode()
            if len(body)>BODY_LIMIT:raise ValueError()
        except (ValueError,OSError):
            reply(400,dict(status='failed',error='Enter a question of 1–3,000 characters.'));return True
    try:
        config=json.loads(CONFIG.read_text())
        request=urllib.request.Request('http://192.168.0.4:11438/job',data=body,
            headers={'Authorization':'Bearer '+config['token'],'Content-Type':'application/json'})
        try:response=urllib.request.urlopen(request,timeout=5)
        except urllib.error.HTTPError as exc:response=exc
        with response:
            raw=response.read(131073);code=response.status
        if len(raw)>131072:raise ValueError()
        reply(code,json.loads(raw))
    except Exception:
        reply(503,dict(status='failed',model='Nemotron Bolt E4B · A310',error='Qwen is unavailable. Try again shortly.'))
    return True
