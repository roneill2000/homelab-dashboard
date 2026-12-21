import json
from pathlib import Path
import unittest
from unittest.mock import patch
import ai_monitor as a

# The health replies here are fakes: no connection check, and Flash (:8090, retired 19 Dec 2026) still parses.
_module_patches = [patch.object(a, 'game_paused_cached', return_value=False),
                   patch.object(a, 'RETIRED_PORTS', frozenset()), patch.object(a, 'reach', lambda port: None)]


def setUpModule():
    for p in _module_patches:
        p.start()


def tearDownModule():
    for p in _module_patches:
        p.stop()


class AITests(unittest.TestCase):
 def setUp(self):
  for target, kw in (('qwen4', {'side_effect': TimeoutError}), ('nemo', {'side_effect': TimeoutError}), ('game_paused_cached', {'return_value': False})):
   p = patch.object(a, target, **kw); p.start(); self.addCleanup(p.stop)
 def test_context_is_runtime_or_configured_not_training_maximum(self):
  data={'data':[{'id':'large','context_length':262144,'status':{'value':'loaded','args':['--ctx-size','16384'],'preset':'private'},'meta':{'n_ctx':32768}}, {'id':'small','context_length':131072,'status':{'value':'unloaded','args':['--ctx-size','16384','--api-key','do-not-export']}}]}
  items=a.models(data)
  self.assertEqual(items[0]['context_tokens'],32768);self.assertEqual(items[0]['context_source'],'runtime')
  self.assertEqual(items[1]['context_tokens'],16384);self.assertEqual(items[1]['state'],'unloaded')
  self.assertNotIn('do-not-export',json.dumps(items));self.assertNotIn('private',json.dumps(items))
 def test_missing_context_is_unknown_and_bad_shapes_rejected(self):
  self.assertIsNone(a.models({'data':[{'id':'a','context_length':262144}]})[0]['context_tokens'])
  self.assertEqual(a.models({'data':[]}),[])
  for value in ({},{'data':'wrong'},{'data':[{}]}):
   with self.assertRaises(ValueError):a.models(value)
 def test_duplicate_ids_are_not_counted_twice(self):
  self.assertEqual(len(a.models({'data':[{'id':'a'},{'id':'a'}]})),1)
 def test_failure_keeps_last_inventory_but_marks_unavailable(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':True}),patch.object(a,'webui',return_value={'version':'test'}),patch.object(a,'desktop',return_value={'models':[{'id':'a','state':'loaded'}]}):
   a.collect(1000);self.assertTrue(a.snapshot()['desktop']['online'])
   with patch.object(a,'desktop',side_effect=TimeoutError):a.collect(1031)
   result=a.snapshot()['desktop'];self.assertFalse(result['online']);self.assertEqual(result['last_success_at'],1000);self.assertEqual(result['models'][0]['id'],'a')
   self.assertTrue(a.snapshot()['webui']['online'])
   a.collect(1062);self.assertTrue(a.snapshot()['desktop']['online']);self.assertIsNone(a.snapshot()['desktop']['error']);self.assertEqual(a.snapshot()['desktop']['last_success_at'],1062)
 def test_cold_start_while_pc_is_offline(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':True}),patch.object(a,'webui',return_value={'version':'test'}),patch.object(a,'desktop',side_effect=TimeoutError):
   a.collect(1000)
   result=a.snapshot();self.assertTrue(result['webui']['online']);self.assertFalse(result['desktop']['online']);self.assertNotIn('models',result['desktop']);self.assertNotIn('last_success_at',result['desktop'])
 def test_poll_is_cached_and_snapshot_cannot_mutate_state(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':True}),patch.object(a,'webui',return_value={}) as web,patch.object(a,'desktop',return_value={'models':[{'id':'a'}]}) as desk:
   a.collect(1000,min_interval=30);a.collect(1010,min_interval=30);self.assertEqual(desk.call_count,1)
   result=a.snapshot();result['desktop']['models'][0]['id']='changed'
   self.assertEqual(a.snapshot()['desktop']['models'][0]['id'],'a')

 def test_basalt_health_is_parsed_and_foreign_services_rejected(self):
  with patch.object(a,'fetch',return_value={'service':'basalt','model':'qwen3.8-flash-basalt','loaded':True,'max_context':32768,'images':True,'api_key':False}):
   self.assertEqual(a.basalt(),{'model':'qwen3.8-flash-basalt','loaded':True,'context_tokens':32768,'images':True})
  with patch.object(a,'fetch',return_value={'service':'basalt','loaded':'yes','max_context':-1}):
   r=a.basalt();self.assertFalse(r['loaded']);self.assertIsNone(r['context_tokens']);self.assertEqual(r['model'],'')
  with patch.object(a,'fetch',return_value={'status':'ok'}):
   with self.assertRaises(ValueError):a.basalt()
 def test_basalt_offline_does_not_affect_desktop(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}),patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'flash',side_effect=TimeoutError):
   a.collect(1000);r=a.snapshot();self.assertFalse(r['flash']['online']);self.assertTrue(r['desktop']['online'])

class FlashTests(unittest.TestCase):
 def setUp(self):
  for target, kw in (('qwen4', {'side_effect': TimeoutError}), ('nemo', {'side_effect': TimeoutError}), ('game_paused_cached', {'return_value': False})):
   p = patch.object(a, target, **kw); p.start(); self.addCleanup(p.stop)
 # 30 Nov 2026: Flash Smart runs on Basalt (:8090) and is polled like the Inkling server
 # (SPEC-flash-smart-dashboard-20261130, B1). Every read below is a fake.
 def test_flash_polls_basalt_health_on_8090(self):
  seen=[]
  def fetch(url,token=None,timeout=None):
   seen.append(url)
   return {'status':'ok','max_context':131072,'model':'qwen3.8-flash-smart-basalt','images':False,'loaded':True,'service':'basalt'}
  with patch.object(a,'fetch',side_effect=fetch):
   r=a.flash()
  self.assertEqual(seen,['http://192.168.0.12:8090/health'])
  self.assertEqual(r,dict(model='qwen3.8-flash-smart-basalt',loaded=True,context_tokens=131072,images=False))
  self.assertEqual(a.FLASH_PORT,8090)
 def test_collect_polls_flash_so_a_loaded_flash_is_visible(self):
  # Before B1 the collector never read :8090, so a loaded Flash was invisible in the model list, the widget and the
  # awake signal. It is now its own source, online and parsed, while a source that is down stays down.
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}), \
       patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'kv',side_effect=TimeoutError), \
       patch.object(a,'ink',side_effect=TimeoutError), \
       patch.object(a,'flash',return_value={'model':'qwen3.8-flash-smart-basalt','loaded':True,'context_tokens':131072}):
   a.collect(1000)
   r=a.snapshot()
  self.assertEqual((r['flash']['online'],r['flash']['loaded'],r['flash']['model'],r['flash']['last_success_at']),
                   (True,True,'qwen3.8-flash-smart-basalt',1000))
  self.assertIs(r['qwen4']['online'],False);self.assertIs(r['kv']['online'],False)
 def test_flash_failure_keeps_the_last_reading(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}), \
       patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'kv',side_effect=TimeoutError), \
       patch.object(a,'ink',side_effect=TimeoutError), \
       patch.object(a,'flash',return_value={'model':'qwen3.8-flash-smart-basalt','loaded':True}):
   a.collect(1000)
   with patch.object(a,'_last_poll',0),patch.object(a,'flash',side_effect=TimeoutError):a.collect(1031)
   r=a.snapshot()['flash']
  self.assertFalse(r['online']);self.assertEqual(r['last_success_at'],1000);self.assertEqual(r['model'],'qwen3.8-flash-smart-basalt')
  self.assertEqual(r['error'],'Source unavailable')
 def test_loaded_flash_speed_goes_to_desktop(self):
  result={'desktop':{'online':True,'is_active':False},
          'flash':{'online':True,'loaded':True,'model':'qwen3.8-flash-smart-basalt'}}
  with patch.object(a,'_live_until',10**12),patch.object(a,'basalt_live',side_effect=lambda port,now:(36.0,False) if port==8090 else None):
   a.apply_basalt_speed(result,1000)
  d=result['desktop']
  self.assertEqual((d['active_engine'],d['active_speed'],d['active_model']),('basalt',36.0,'qwen3.8-flash-smart-basalt'))
 def test_flash_alone_is_enough_to_call_the_pc_awake(self):
  # The awake signal: llama-server asleep and no Inkling must not hide a loaded Flash (B1).
  latest={'desktop':{'online':False},'kv':{'online':False},'ink':{'online':False},
          'flash':{'online':True,'last_success_at':1500}}
  with patch.object(a,'_latest',latest),patch.object(a,'_pc_gpu',{'latest':None,'history':[],'error':None,'last_try':0}):
   self.assertEqual(a.pc_awake_detail(1510),(True,'flash',1500))
   self.assertTrue(a.pc_awake(1510))
  with patch.object(a,'_latest',{**latest,'flash':{'online':False}}),patch.object(a,'_pc_gpu',{'latest':None,'history':[],'error':None,'last_try':0}):
   self.assertEqual(a.pc_awake_detail(1510),(False,None,None))
 def test_flash_is_a_monitor_engine(self):
  self.assertIn(('basalt','flash'),a.MONITOR_ENGINES)
  self.assertEqual([k for _,k in a.MONITOR_ENGINES],['desktop','kv','qwen4','flash','nemo','glimmer'])


if __name__=='__main__':unittest.main()

class SlotPollingTests(unittest.TestCase):
 # GET /slots resets llama.cpp's idle timer, so it may only be polled while watched or every WATCHDOG_INTERVAL.
 def run_desktop(self,t,slots,state='loaded'):
  from unittest.mock import MagicMock
  cfg=MagicMock();cfg.read_text.return_value=json.dumps({'url':'http://192.168.0.12:8080/v1','token':'k'})
  calls=[]
  def fetch(url,token=None):
   calls.append(url)
   if url.endswith('/models'):return {'data':[{'id':'m','status':{'value':state}}]}
   return slots
  with patch.object(a,'CONFIG',cfg),patch.object(a,'fetch',side_effect=fetch),patch('time.time',return_value=t):
   a.desktop()
  return [c for c in calls if '/slots' in c]
 def setUp(self):
  for name,val in (('_live_until',0),('_last_slot_check',0),('_stuck',None),('_watchdog',{}),('_token_samples',[])):
   p=patch.object(a,name,val);p.start();self.addCleanup(p.stop)
 def test_idle_model_is_not_polled_between_watchdog_checks(self):
  idle=[{'id':0,'is_processing':False}]
  self.assertEqual(len(self.run_desktop(10000,idle)),1)          # first check is due
  for t in (10001,10100,10350):self.assertEqual(self.run_desktop(t,idle),[])
  self.assertEqual(len(self.run_desktop(10361,idle)),1)          # next one after 360 s, longer than the 300 s idle timer
 def test_watching_polls_every_time_and_sleeping_model_never(self):
  idle=[{'id':0,'is_processing':False}]
  with patch('time.time',return_value=20000):a.request_live(30)
  for t in (20001,20002,20003):self.assertEqual(len(self.run_desktop(t,idle)),1)
  self.assertTrue(all('autoload=false' in c for c in self.run_desktop(20004,idle)))
  self.assertEqual(self.run_desktop(20005,idle,state='sleeping'),[])
 def test_stuck_generation_unloads_once_and_progress_does_not(self):
  stuck=[{'id':0,'is_processing':True,'id_task':7,'next_token':[{'n_decoded':42}]}]
  with patch.object(a,'unload') as un:
   self.run_desktop(30000,stuck);self.run_desktop(30361,stuck)
   un.assert_called_once_with('http://192.168.0.12:8080','k','m')
   self.assertEqual(a._watchdog['action'],'unloaded')
  with patch.object(a,'unload') as un:
   for i,t in enumerate((40000,40361,40722)):
    self.run_desktop(t,[{'id':0,'is_processing':True,'id_task':8,'next_token':[{'n_decoded':100+i*50}]}])
   un.assert_not_called()

class PcGpuTests(unittest.TestCase):
 # The gaming PC's GPU endpoint is read only while someone is watching, at most every 2 s, never with zeros invented.
 def setUp(self):
  p=patch.object(a,'_pc_gpu',{'latest':None,'history':[],'error':None,'last_try':0});p.start();self.addCleanup(p.stop)
 def test_throttled_sampled_and_capped(self):
  reading={'name':'RTX','power_w':120.5,'temperature_c':61,'utilization_pct':97,'vram_used_mib':15000,'vram_total_mib':16303,'fan_pct':45,'clock_mhz':2700,'bogus':'x','power_limit_w':True}
  with patch.object(a,'fetch',return_value=reading) as f:
   a.pc_gpu_poll(1000);a.pc_gpu_poll(1001);self.assertEqual(f.call_count,1)
   for t in range(1002,1400,2):a.pc_gpu_poll(t)
  latest=a._pc_gpu['latest'];self.assertEqual(latest['power_w'],120.5);self.assertNotIn('bogus',latest);self.assertNotIn('power_limit_w',latest)
  self.assertEqual(len(a._pc_gpu['history']),150)
 def test_hardware_fields_pass_through_a_refused_one_does_not(self):
  reading={'name':'RTX','power_w':152.5,'clock_mhz':3180,'pcie_gen':5,'pcie_gen_max':5,'pcie_width':16,'pcie_width_max':16,
           'sm_clock_mhz':3180,'mem_clock_mhz':16301,'pstate':1,'clock_reasons':1024,'bogus':'x'}
  with patch.object(a,'fetch',return_value=reading):a.pc_gpu_poll(3000)
  latest=a._pc_gpu['latest']
  self.assertEqual((latest['pcie_gen'],latest['pcie_width_max'],latest['sm_clock_mhz'],latest['mem_clock_mhz']), (5,16,3180,16301))
  self.assertEqual(latest['pstate'],1)   # P-state as a number
  self.assertEqual(latest['clock_reasons'],1024)  # the clocks-event bitmask, passed as one integer
  self.assertNotIn('bogus',latest)
  # A field the exporter left out (or sent as text) stays out: the panel renders without it.
  with patch.object(a,'fetch',return_value={'power_w':150,'pcie_gen':None,'clock_reasons':'0x400'}):a.pc_gpu_poll(3010)
  for key in ('pcie_gen','clock_reasons','pstate','sm_clock_mhz'):self.assertNotIn(key,a._pc_gpu['latest'])
 def test_failure_keeps_last_reading_and_reports_error(self):
  with patch.object(a,'fetch',return_value={'power_w':80}):a.pc_gpu_poll(2000)
  with patch.object(a,'fetch',side_effect=TimeoutError):a.pc_gpu_poll(2003)
  self.assertEqual(a._pc_gpu['latest']['power_w'],80);self.assertEqual(a._pc_gpu['error'],'GPU metrics unavailable')
  with patch.object(a,'fetch',return_value={'error':'GPU reading failed'}):a.pc_gpu_poll(2006)
  self.assertEqual(a._pc_gpu['error'],'GPU metrics unavailable')
 def test_basalt_live_speed_fills_desktop_while_watching(self):
  res={'desktop':{'online':True,'is_active':False,'active_speed':None},'flash':{'online':True,'loaded':True,'model':'qwen3.8-flash-smart-basalt'}}
  with patch.object(a,'_live_until',2000),patch.object(a,'_basalt_hold',{}),patch.object(a,'fetch',return_value={'live':{'state':'generating','tok_s':74.2}}):
   a.apply_basalt_speed(res,1000)
  d=res['desktop'];self.assertEqual(d['active_speed'],74.2);self.assertTrue(d['is_active']);self.assertFalse(d['is_recent']);self.assertEqual(d['active_model'],'qwen3.8-flash-smart-basalt')
 def test_kv_speed_feeds_desktop_live_fields(self):
  res={'desktop':{'online':True,'is_active':False},'kv':{'online':True,'is_active':True,'active_speed':42.5,'is_recent':False,'active_model':'qwen3.8-27b'}}
  a.apply_kv_speed(res)
  self.assertEqual((res['desktop']['active_speed'],res['desktop']['active_model'],res['desktop']['active_engine']),(42.5,'qwen3.8-27b','kvllama'))
  busy={'desktop':{'online':True,'is_active':True,'active_speed':200,'active_model':'gemma'},'kv':{'online':True,'is_active':True,'active_speed':40}}
  a.apply_kv_speed(busy); self.assertEqual(busy['desktop']['active_speed'],200)
  idle={'desktop':{'online':True,'is_active':False},'kv':{'online':True,'is_active':False}}
  a.apply_kv_speed(idle); self.assertNotIn('active_speed',idle['desktop'])
 def test_basalt_speed_held_briefly_then_cleared(self):
  with patch.object(a,'_basalt_hold',{}):
   with patch.object(a,'fetch',return_value={'live':{'tok_s':70.0}}):self.assertEqual(a.basalt_live(8090,1000),(70.0,False))
   with patch.object(a,'fetch',return_value={'live':{'tok_s':None}}):
    self.assertEqual(a.basalt_live(8090,1004),(70.0,True));self.assertIsNone(a.basalt_live(8090,1006))
 def test_basalt_speed_skipped_when_not_watching_or_llama_active(self):
  for until,active in ((0,False),(2000,True)):
   res={'desktop':{'online':True,'is_active':active,'active_speed':5},'ink':{'online':True,'loaded':True}}
   with patch.object(a,'_live_until',until),patch.object(a,'fetch',side_effect=AssertionError):a.apply_basalt_speed(res,1000)
   self.assertEqual(res['desktop']['active_speed'],5)

class KvTests(unittest.TestCase):
 def setUp(self):
  kv_clean={'token_samples':[],'last_speed':None,'last_active_at':0,'last_active_model':None,'last_slot_check':0,'stuck':None,'watchdog':{}}
  for name,val in (('_live_until',0),('_kv_state',kv_clean)):
   p=patch.object(a,name,val);p.start();self.addCleanup(p.stop)
 def test_kv_polls_8092_models_slots_speed_and_watchdog(self):
  from unittest.mock import MagicMock
  cfg=MagicMock();cfg.read_text.return_value=json.dumps({'url':'http://192.168.0.12:8080/v1','token':'k'})
  seen=[]
  slots=[{'id':0,'is_processing':True,'id_task':1,'next_token':[{'n_decoded':100}]}]
  def fetch(url,token=None):
   seen.append((url,token))
   if url.endswith('/models'):return {'data':[{'id':'qwen3.8-27b','status':{'value':'loaded'}}]}
   return slots
  with patch.object(a,'CONFIG',cfg),patch.object(a,'fetch',side_effect=fetch),patch('time.time',return_value=10000):
   a.request_live(30)
   r1=a.kv()
  self.assertEqual(seen,[('http://192.168.0.12:8092/v1/models','k'),('http://192.168.0.12:8092/slots?model=qwen3.8-27b&autoload=false','k')])
  self.assertEqual(r1['models'][0]['id'],'qwen3.8-27b');self.assertTrue(r1['is_active']);self.assertEqual(r1['active_model'],'qwen3.8-27b')
  slots=[{'id':0,'is_processing':True,'id_task':1,'next_token':[{'n_decoded':140}]}]
  with patch.object(a,'CONFIG',cfg),patch.object(a,'fetch',side_effect=fetch),patch('time.time',return_value=10002):
   r2=a.kv()
  self.assertEqual(r2['active_speed'],20.0)
  with patch.object(a,'CONFIG',cfg),patch.object(a,'fetch',side_effect=fetch),patch.object(a,'unload') as un,patch('time.time',return_value=10363):
   r3=a.kv()
  un.assert_called_once_with('http://192.168.0.12:8092','k','qwen3.8-27b')
  self.assertEqual(r3['watchdog']['action'],'unloaded')
 def test_collect_reports_kv_key_independently_of_desktop(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={'version':'test'}), \
       patch.object(a,'desktop',return_value={'models':[],'online':True}),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':False}), \
       patch.object(a,'qwen4',side_effect=TimeoutError),patch.object(a,'nemo',side_effect=TimeoutError), \
       patch.object(a,'kv',return_value={'models':[{'id':'qwen3.8-27b','state':'loaded'}],'active_speed':31.5,'is_active':True,'is_recent':False,'active_model':'qwen3.8-27b','live':True,'watchdog':None}):
   a.collect(1000)
   snap=a.snapshot()
  self.assertTrue(snap['kv']['online']);self.assertEqual(snap['kv']['active_model'],'qwen3.8-27b');self.assertEqual(snap['kv']['active_speed'],31.5)
  self.assertTrue(snap['desktop']['online']);self.assertEqual(snap['desktop']['models'],[])
  with patch.object(a,'_latest',snap),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}), \
       patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':False}), \
       patch.object(a,'qwen4',side_effect=TimeoutError),patch.object(a,'nemo',side_effect=TimeoutError), \
       patch.object(a,'kv',side_effect=TimeoutError):
   a.collect(1031)
   snap2=a.snapshot()
  self.assertFalse(snap2['kv']['online']);self.assertEqual(snap2['kv']['models'][0]['id'],'qwen3.8-27b');self.assertTrue(snap2['desktop']['online'])
 def test_unload_kvllama_targets_8092(self):
  from unittest.mock import MagicMock
  cfg=MagicMock();cfg.read_text.return_value=json.dumps({'url':'http://192.168.0.12:8080/v1','token':'k'})
  with patch.object(a,'CONFIG',cfg),patch.object(a,'fetch',return_value={'data':[{'id':'qwen3.8-27b','status':{'value':'loaded'}}]}),patch.object(a,'unload') as un:
   a.unload_kvllama()
  un.assert_called_once_with('http://192.168.0.12:8092','k','qwen3.8-27b')

class Qwen4Tests(unittest.TestCase):
 # 5 Dec 2026: Qwen4-35B-A3B moved from the mainline llama.cpp router (:8094, retired, kept stopped) to its own
 # Basalt server (:8095, task Basalt-Qwen4) and is polled like ink() and flash().
 def setUp(self):
  p=patch.object(a,'_live_until',0);p.start();self.addCleanup(p.stop)
  p2=patch.object(a,'nemo',side_effect=TimeoutError);p2.start();self.addCleanup(p2.stop)
 def test_qwen4_polls_basalt_health_on_8095(self):
  seen=[]
  def fetch(url,token=None,timeout=None):
   seen.append(url)
   return {'status':'ok','max_context':262144,'model':'qwen4-35b-a3b','images':True,'loaded':True,'service':'basalt'}
  with patch.object(a,'fetch',side_effect=fetch):
   r=a.qwen4()
  self.assertEqual(seen,['http://192.168.0.12:8095/health'])
  self.assertEqual(r,dict(model='qwen4-35b-a3b',loaded=True,context_tokens=262144,images=True))
  self.assertEqual(a.QWEN4_PORT,8095)
 def test_loaded_qwen4_speed_goes_to_desktop(self):
  result={'desktop':{'online':True,'is_active':False},'kv':{'online':True,'is_active':False},
          'qwen4':{'online':True,'loaded':True,'model':'qwen4-35b-a3b'}}
  with patch.object(a,'_live_until',10**12),patch.object(a,'basalt_live',side_effect=lambda port,now:(269.0,False) if port==8095 else None):
   a.apply_basalt_speed(result,1000)
  self.assertEqual((result['desktop']['active_engine'],result['desktop']['active_speed'],result['desktop']['active_model']),
                   ('q4basalt',269.0,'qwen4-35b-a3b'))
 def test_qwen4_speed_wins_only_when_llama_and_kv_are_idle(self):
  # collect() runs apply_kv_speed before apply_basalt_speed: a generating KV router marks the desktop active,
  # so a stale loaded report from :8095 must not overwrite its speed fields (one GPU).
  kvwin={'desktop':{'online':True,'is_active':False},'kv':{'online':True,'is_active':True,'active_speed':150.0},
         'qwen4':{'online':True,'loaded':True,'model':'qwen4-35b-a3b'}}
  with patch.object(a,'_live_until',10**12),patch.object(a,'basalt_live',side_effect=lambda port,now:(269.0,False) if port==8095 else None):
   a.apply_kv_speed(kvwin)
   a.apply_basalt_speed(kvwin,1000)
  self.assertEqual((kvwin['desktop']['active_speed'],kvwin['desktop']['active_engine']),(150.0,'kvllama'))
 def test_collect_reports_qwen4_key_independently_of_desktop(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}), \
       patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':False}), \
       patch.object(a,'kv',return_value={'models':[]}), \
       patch.object(a,'qwen4',return_value={'model':'qwen4-35b-a3b','loaded':True,'context_tokens':262144,'images':True}):
   a.collect(1000)
   snap=a.snapshot()
  self.assertTrue(snap['qwen4']['online']);self.assertEqual(snap['qwen4']['model'],'qwen4-35b-a3b')
  with patch.object(a,'_latest',snap),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}), \
       patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'flash',side_effect=TimeoutError),patch.object(a,'ink',return_value={'model':'m','loaded':False}), \
       patch.object(a,'kv',side_effect=TimeoutError),patch.object(a,'qwen4',side_effect=TimeoutError):
   a.collect(1031)
   snap2=a.snapshot()
  self.assertFalse(snap2['qwen4']['online']);self.assertEqual(snap2['qwen4']['model'],'qwen4-35b-a3b')
 def test_q4basalt_is_a_monitor_engine_on_8095(self):
  self.assertIn(('q4basalt','qwen4'),a.MONITOR_ENGINES)
  latest={'desktop':{'online':True,'models':[{'id':'gemma','state':'unloaded'}]},'kv':{'online':True,'models':[{'id':'qwen3.8-27b','state':'unloaded'}]}, \
          'qwen4':{'online':True,'model':'qwen4-35b-a3b','loaded':True},'flash':{'online':False},'ink':{'online':False}}
  key,st=a.monitor_engine(latest)
  self.assertEqual(key,'q4basalt');self.assertEqual(st['model'],'qwen4-35b-a3b')

class NemoTests(unittest.TestCase):
 # 18 Dec 2026: Inkling retired; NemoChonk 95B runs on Basalt (:8096).
 def test_nemo_polls_basalt_health_on_8096(self):
  seen=[]
  def fetch(url,token=None,timeout=None):
   seen.append(url)
   return {'status':'ok','max_context':262144,'model':'nemochonk-nano-95b','images':False,'loaded':True,'service':'basalt'}
  with patch.object(a,'fetch',side_effect=fetch):
   r=a.nemo()
  self.assertEqual(seen,['http://192.168.0.12:8096/health'])
  self.assertEqual(r,dict(model='nemochonk-nano-95b',loaded=True,context_tokens=262144,images=False))
 def test_loaded_nemo_speed_goes_to_desktop(self):
  result={'desktop':{'online':True,'is_active':False},
          'nemo':{'online':True,'loaded':True,'model':'nemochonk-nano-95b'}}
  with patch.object(a,'_live_until',10**12),patch.object(a,'basalt_live',side_effect=lambda port,now:(55.0,False) if port==8096 else None):
   a.apply_basalt_speed(result,1000)
  self.assertEqual(result['desktop']['active_engine'],'nemobasalt');self.assertEqual(result['desktop']['active_speed'],55.0)
