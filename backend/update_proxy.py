"""Dashboard-only bridge to Proxmox `homelab-update` over a restricted SSH key."""
import json
import subprocess
import threading
import time
import urllib.parse

import qwen_proxy
from pc_net import PC_MAC, pc_awake, sleep_pc, wake_pc  # gaming PC helpers (shared with gpu_broker)

KEY='/etc/homelab-dashboard/update_ed25519'
KNOWN='/etc/homelab-dashboard/update_known_hosts'
TARGET='root@192.168.0.3'
CACHE={'at':0,'body':None};LOCK=threading.Lock()
FLEET={'at':0,'body':None};FLEET_LOCK=threading.Lock()
EVENTS={'at':0,'body':None};EVENTS_LOCK=threading.Lock()
AGENTS={'at':0,'body':None};AGENTS_LOCK=threading.Lock()


def agents(force=False):
    """GET /api/agents: the agent fleet status (pi-queue jobs, agent systemd units, recent change-log entries)
    from Proxmox's homelab-update agents probe. 30 s cache. Before the Proxmox-side probe is deployed (or when
    either agent host is unreachable) this answers {ok: false, available: false} - never an error to the app."""
    with AGENTS_LOCK:
        if not force and AGENTS['body'] is not None and time.time()-AGENTS['at']<30:
            return AGENTS['body']
        try:
            body=remote('agents',timeout=20)
        except Exception:
            body=None
        if not isinstance(body,dict) or body.get('observed_at') is None:
            body=dict(ok=False,available=False)
        else:
            body=dict(ok=True,available=True,**body)
        AGENTS.update(at=time.time(),body=body)
        return body


def remote(command,timeout=15):
    args=['ssh','-i',KEY,'-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','UserKnownHostsFile='+KNOWN,
          '-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',TARGET,command]
    r=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
    if r.returncode:raise RuntimeError('ssh exited %d'%r.returncode)
    return json.loads(r.stdout)


def status():
    with LOCK:
        if CACHE['body'] is not None and time.time()-CACHE['at']<2:return CACHE['body']
        body=remote('status');CACHE.update(at=time.time(),body=body);return body


def _refresh_fleet():
    try:
        body=remote('health',timeout=90)
        with FLEET_LOCK:FLEET.update(at=time.time(),body=body)
    finally:
        with FLEET_LOCK:FLEET['refreshing']=False


def _fleet_loop():
    # Keep host and backup status fresh whether or not anyone is looking, so opening the app or site shows a current
    # answer at once instead of an old copy or the ~8 s probe. Every 50 s (under the 60 s cache age), 12 s while a cloud
    # backup uploads so its progress bar moves.
    while True:
        with FLEET_LOCK:
            busy=FLEET.get('refreshing')
            if not busy:FLEET['refreshing']=True
        if not busy:
            try:_refresh_fleet()
            except Exception:pass
        try:events(wait=False)  # keeps the timeline warm too (refreshes itself in the background every 5 min)
        except Exception:pass
        with FLEET_LOCK:body=FLEET['body']
        running=isinstance(body,dict) and (body.get('cloud_backup') or {}).get('running')
        time.sleep(12 if running else 50)


_LOOP={'started':False};_LOOP_LOCK=threading.Lock()


def start_fleet_loop():
    import os
    if not os.path.exists(KEY):return False  # only on the dashboard host (tests and previews never probe Proxmox)
    with _LOOP_LOCK:
        if _LOOP['started']:return False
        _LOOP['started']=True
    threading.Thread(target=_fleet_loop,name='fleet-refresh',daemon=True).start()
    return True


def fleet():
    # Read-only container health and backup state from Proxmox. A probe takes ~8 s, so once there is a result it is
    # answered at once and refreshed in the background when over a minute old; only the very first call waits.
    # checked_at lets the page ask again shortly after it was handed an old copy.
    with FLEET_LOCK:
        body,at=FLEET['body'],FLEET['at']
        # While a cloud backup runs, refresh every 15 s so its progress bar moves; otherwise once a minute.
        ttl=15 if isinstance(body,dict) and (body.get('cloud_backup') or {}).get('running') else 60
        stale=body is None or time.time()-at>=ttl
        start=stale and not FLEET.get('refreshing')
        if start:FLEET['refreshing']=True
    if body is None:
        if start:_refresh_fleet()
        else:
            for _ in range(900):
                time.sleep(0.1)
                with FLEET_LOCK:
                    if FLEET['body'] is not None:break
        with FLEET_LOCK:body,at=FLEET['body'],FLEET['at']
        if body is None:raise RuntimeError('fleet probe failed')
    elif start:threading.Thread(target=_refresh_fleet,daemon=True).start()
    return dict(body,checked_at=int(at)) if isinstance(body,dict) else body


def _refresh_events():
    try:
        body=remote('events',timeout=90)
        with EVENTS_LOCK:EVENTS.update(at=time.time(),body=body)
    finally:
        with EVENTS_LOCK:EVENTS['refreshing']=False


def events(wait=True):
    # "What changed" timeline from Proxmox. Collecting takes ~15 s, so the last answer is served at once and refreshed in
    # the background when over five minutes old (the fleet loop also keeps it warm); only the very first call waits.
    with EVENTS_LOCK:
        body,at=EVENTS['body'],EVENTS['at']
        start=(body is None or time.time()-at>=300) and not EVENTS.get('refreshing')
        if start:EVENTS['refreshing']=True
    if start and (body is None and wait):
        _refresh_events()
        with EVENTS_LOCK:body=EVENTS['body']
    elif start:threading.Thread(target=_refresh_events,daemon=True).start()
    if body is None and wait:  # a background refresh is already collecting it: wait for that instead of failing
        for _ in range(900):
            time.sleep(0.1)
            with EVENTS_LOCK:
                body=EVENTS['body']
                if body is not None or not EVENTS.get('refreshing'):break
        if body is None:raise RuntimeError('events unavailable')
    return body



def handle(handler,post=False):
    start_fleet_loop()
    path=urllib.parse.urlparse(handler.path).path
    import download_proxy
    if download_proxy.handle(handler,post):return True
    import maintenance
    if maintenance.handle(handler,post):return True
    if path=='/api/action/sleep-pc' and post:
        def answer(code,data):
            qwen_proxy.send_json(handler,code,data)
        if not qwen_proxy.same_origin(handler,'X-Dashboard-Action'):
            answer(403,dict(ok=False,error='Use the homepage to run this action.'));return True
        if not qwen_proxy.check_action_body(handler):return True
        try:
            length=int(handler.headers.get('Content-Length','0'))
            body=json.loads(handler.rfile.read(length)) if 0<length<=256 else {}
            # Idempotent: asleep already is success, not "could not reach" (Ryan, 30 Oct 2026).
            if not pc_awake():answer(200,dict(ok=True,already=True,action='already asleep'));return True
            result=sleep_pc(force=bool(isinstance(body,dict) and body.get('force') is True))
            answer(200 if result.get('ok') else 409,result)
        except Exception:
            answer(503,dict(ok=False,error='Could not reach the gaming PC.'))
        return True
    if path=='/api/action/ai-engine' and post:
        def answer(code,data):
            qwen_proxy.send_json(handler,code,data)
        if not qwen_proxy.same_origin(handler,'X-Dashboard-Action'):
            answer(403,dict(ok=False,error='Use the homepage to run this action.'));return True
        if not qwen_proxy.check_action_body(handler):return True
        import ai_monitor
        try:
            length=int(handler.headers.get('Content-Length','0'))
            body=json.loads(handler.rfile.read(length)) if 0<length<=256 else {}
            ok,state=ai_monitor.switch_engine(body.get('engine') if isinstance(body,dict) else None)
            answer(202 if ok else 409,dict(state,ok=ok))
        except ValueError:
            answer(400,dict(ok=False,error='Bad request'))
        return True
    if path=='/api/action/wake-pc' and post:
        def answer(code,data):
            qwen_proxy.send_json(handler,code,data)
        if not qwen_proxy.same_origin(handler,'X-Dashboard-Action'):
            answer(403,dict(ok=False,error='Use the homepage to run this action.'));return True
        if not qwen_proxy.check_action_body(handler):return True
        # Idempotent: an awake PC is reported as such instead of being sent another wake signal.
        if pc_awake():
            # Awake: no wake signal, but a sleep countdown in progress is cancelled (Wake means "keep it on").
            try:cancelled=sleep_pc(command='cancel').get('cancelled') is True
            except Exception:cancelled=False
            answer(200,dict(ok=True,already=True,cancelled_sleep=cancelled));return True
        try:wake_pc();answer(200,dict(ok=True))
        except OSError:answer(503,dict(ok=False,error='Could not send the wake signal.'))
        return True
    if path=='/api/events' and not post:
        try:raw=json.dumps(events()).encode();code=200
        except Exception:raw=json.dumps(dict(error='Timeline unavailable.')).encode();code=503
        qwen_proxy.send_json(handler,code,raw);return True
    if path=='/api/fleet' and not post:
        raw=b''
        try:raw=json.dumps(fleet()).encode();code=200
        except Exception:raw=json.dumps(dict(error='Fleet health unavailable.')).encode();code=503
        qwen_proxy.send_json(handler,code,raw);return True
    if path=='/api/agents' and not post:
        try:qwen_proxy.send_json(handler,200,agents())
        except Exception:qwen_proxy.send_json(handler,503,dict(ok=False,available=False,error='Agent status unavailable.'))
        return True
    if path=='/api/action/ai-queue-release' and post:
        def answer(code,data):
            qwen_proxy.send_json(handler,code,data)
        if not qwen_proxy.same_origin(handler,'X-Dashboard-Action'):
            answer(403,dict(ok=False,error='Use the homepage to run this action.'));return True
        if not qwen_proxy.check_action_body(handler):return True
        try:
            length=int(handler.headers.get('Content-Length','0'))
            body=handler.rfile.read(length) if 0<length<=512 else (b'' if length==0 else None)
            if body is None:raise ValueError()
        except (ValueError,TypeError):
            answer(400,dict(ok=False,error='Invalid request body.'));return True
        code,data=qwen_proxy.queue_release(body)
        answer(code,data);return True
    if path=='/api/action/ai-pause' and post:
        def answer(code,data):
            qwen_proxy.send_json(handler,code,data)
        if not qwen_proxy.same_origin(handler,'X-Dashboard-Action'):
            answer(403,dict(ok=False,error='Use the homepage to run this action.'));return True
        if not qwen_proxy.check_action_body(handler):return True
        import ai_monitor
        try:
            length=int(handler.headers.get('Content-Length','0'))
            body=json.loads(handler.rfile.read(length)) if 0<length<=256 else ({} if length==0 else None)
            if body is None:raise ValueError()
            paused=body.get('paused') if isinstance(body,dict) else None
            if not isinstance(paused,bool):raise ValueError()
        except (ValueError,TypeError):
            answer(400,dict(ok=False,error='Send {"paused": true} or {"paused": false}.'));return True
        try:
            state=ai_monitor.set_manual_pause(paused)
        except OSError:
            answer(503,dict(ok=False,error='The pause state could not be saved.'));return True
        if paused:
            # A sleep countdown must not put the PC to sleep under a game that is about to start.
            threading.Thread(target=lambda: sleep_pc(command='cancel'),daemon=True).start()
            try:
                unloaded=ai_monitor.unload_all_engines()
            except Exception:
                unloaded={'error':'The engines could not be unloaded; the pause is on regardless.'}
            answer(200,dict(ok=True,paused=True,since=state['since'],unloaded=unloaded));return True
        answer(200,dict(ok=True,paused=False));return True
    if path!='/api/updates':return False
    def reply(code,data):
        qwen_proxy.send_json(handler,code,data)
    if not post:
        try:reply(200,status())
        except Exception:reply(503,dict(error='Update status unavailable.'))
        return True
    if not qwen_proxy.same_origin(handler,'X-Dashboard-Action'):
        reply(403,dict(ok=False,error='Use the homepage to run this action.'));return True
    if not qwen_proxy.check_action_body(handler):return True
    try:
        length=int(handler.headers.get('Content-Length','0'))
        if not 0<length<=256:raise ValueError()
        handler.connection.settimeout(5)
        action=json.loads(handler.rfile.read(length)).get('action')
        if action not in ('check','start'):raise ValueError()
    except (ValueError,OSError,AttributeError):
        reply(400,dict(ok=False,error='Invalid request.'));return True
    try:
        result=remote(action)
        with LOCK:CACHE['at']=0
        reply(200 if result.get('ok') else 409,result)
    except Exception:
        reply(503,dict(ok=False,error='Could not reach Proxmox.'))
    return True
