import json
from pathlib import Path
import unittest
from unittest.mock import patch
import ai_monitor as a

class AITests(unittest.TestCase):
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
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'strata',return_value={'model':'m','loaded':True}),patch.object(a,'webui',return_value={'version':'test'}),patch.object(a,'desktop',return_value={'models':[{'id':'a','state':'loaded'}]}):
   a.collect(1000);self.assertTrue(a.snapshot()['desktop']['online'])
   with patch.object(a,'desktop',side_effect=TimeoutError):a.collect(1031)
   result=a.snapshot()['desktop'];self.assertFalse(result['online']);self.assertEqual(result['last_success_at'],1000);self.assertEqual(result['models'][0]['id'],'a')
   self.assertTrue(a.snapshot()['webui']['online'])
   a.collect(1062);self.assertTrue(a.snapshot()['desktop']['online']);self.assertIsNone(a.snapshot()['desktop']['error']);self.assertEqual(a.snapshot()['desktop']['last_success_at'],1062)
 def test_cold_start_while_pc_is_offline(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'strata',return_value={'model':'m','loaded':True}),patch.object(a,'webui',return_value={'version':'test'}),patch.object(a,'desktop',side_effect=TimeoutError):
   a.collect(1000)
   result=a.snapshot();self.assertTrue(result['webui']['online']);self.assertFalse(result['desktop']['online']);self.assertNotIn('models',result['desktop']);self.assertNotIn('last_success_at',result['desktop'])
 def test_poll_is_cached_and_snapshot_cannot_mutate_state(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'strata',return_value={'model':'m','loaded':True}),patch.object(a,'webui',return_value={}) as web,patch.object(a,'desktop',return_value={'models':[{'id':'a'}]}) as desk:
   a.collect(1000,min_interval=30);a.collect(1010,min_interval=30);self.assertEqual(desk.call_count,1)
   result=a.snapshot();result['desktop']['models'][0]['id']='changed'
   self.assertEqual(a.snapshot()['desktop']['models'][0]['id'],'a')

 def test_strata_health_is_parsed_and_foreign_services_rejected(self):
  with patch.object(a,'fetch',return_value={'service':'strata','model':'swift-1.5-iq3_s','loaded':True,'max_context':32768,'images':True,'api_key':False}):
   self.assertEqual(a.strata(),{'model':'swift-1.5-iq3_s','loaded':True,'context_tokens':32768,'images':True})
  with patch.object(a,'fetch',return_value={'service':'strata','loaded':'yes','max_context':-1}):
   r=a.strata();self.assertFalse(r['loaded']);self.assertIsNone(r['context_tokens']);self.assertEqual(r['model'],'')
  with patch.object(a,'fetch',return_value={'status':'ok'}):
   with self.assertRaises(ValueError):a.strata()
 def test_strata_offline_does_not_affect_desktop(self):
  with patch.object(a,'_latest',{}),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}),patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'strata',side_effect=TimeoutError):
   a.collect(1000);r=a.snapshot();self.assertFalse(r['strata']['online']);self.assertTrue(r['desktop']['online'])

class EngineSwitchTests(unittest.TestCase):
 def setUp(self):
  a._switch={}
  import tempfile;d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup)
  for name,value in (('GPU_LOCK',Path(d.name)/'gpu.lock'),('game_running',lambda:False)):
   p=patch.object(a,name,value);p.start();self.addCleanup(p.stop)
 def test_strata_is_not_loaded_while_a_game_runs(self):
  calls=[]
  with patch.object(a,'game_running',return_value=True),patch.object(a,'unload_llama',side_effect=lambda:calls.append('unload-llama')),patch.object(a,'strata_post',side_effect=lambda p:calls.append(p)):
   a.switch_engine('strata',start=False);a._run_switch('strata')
  self.assertEqual(calls,[]);self.assertEqual(a._switch['state'],'failed');self.assertIn('game',a._switch['message'])
 def test_switches_hold_the_lock_shared_with_the_broker(self):
  import fcntl
  seen=[]
  def probe(p):
   with open(a.GPU_LOCK,'a') as f:
    try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);seen.append('free')
    except BlockingIOError:seen.append('held')
  with patch.object(a,'strata_post',side_effect=probe),patch.object(a,'wait_strata',return_value=True):
   a.switch_engine('llama',start=False);a._run_switch('llama')
  self.assertEqual(seen,['held'])
 def test_switch_to_strata_unloads_llama_then_loads_strata(self):
  calls=[]
  with patch.object(a,'unload_llama',side_effect=lambda:calls.append('unload-llama')),patch.object(a,'strata_post',side_effect=lambda p:calls.append(p)),patch.object(a,'wait_strata',return_value=True):
   ok,state=a.switch_engine('strata',start=False);self.assertTrue(ok);self.assertEqual(state['state'],'running')
   a._run_switch('strata')
  self.assertEqual(calls,['unload-llama','/load']);self.assertEqual(a.snapshot()['switch']['state'],'done')
 def test_switch_to_llama_only_unloads_strata(self):
  calls=[]
  with patch.object(a,'unload_llama',side_effect=lambda:calls.append('unload-llama')),patch.object(a,'strata_post',side_effect=lambda p:calls.append(p)),patch.object(a,'wait_strata',return_value=True):
   a.switch_engine('llama',start=False);a._run_switch('llama')
  self.assertEqual(calls,['/unload'])
 def test_one_switch_at_a_time_and_unknown_targets_rejected(self):
  self.assertTrue(a.switch_engine('strata',start=False)[0])
  ok,state=a.switch_engine('llama',start=False);self.assertFalse(ok);self.assertIn('error',state)
  a._switch={};self.assertFalse(a.switch_engine('gpt',start=False)[0]);self.assertFalse(a.switch_engine(None,start=False)[0])
 def test_unreachable_pc_and_timeout_are_reported_as_failed(self):
  with patch.object(a,'strata_post',side_effect=OSError):
   a.switch_engine('llama',start=False);a._run_switch('llama')
  self.assertEqual(a._switch['state'],'failed');self.assertTrue(a._switch['message'])
  with patch.object(a,'unload_llama'),patch.object(a,'strata_post'),patch.object(a,'wait_strata',return_value=False):
   a.switch_engine('strata',start=False);a._run_switch('strata')
  self.assertEqual(a._switch['state'],'failed')
 def test_wait_strata_polls_until_state_matches(self):
  seq=iter([{'loaded':False},{'loaded':False},{'loaded':True}])
  with patch.object(a,'strata',side_effect=lambda port=8088:next(seq)):
   self.assertTrue(a.wait_strata(True,timeout=60,sleep=lambda s:None))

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
 def test_strata_live_speed_fills_desktop_while_watching(self):
  res={'desktop':{'online':True,'is_active':False,'active_speed':None},'strata':{'online':True,'loaded':True,'model':'flash'},'coder':{'online':True,'loaded':False}}
  with patch.object(a,'_live_until',2000),patch.object(a,'_strata_hold',{}),patch.object(a,'fetch',return_value={'live':{'state':'generating','tok_s':74.2}}):
   a.apply_strata_speed(res,1000)
  d=res['desktop'];self.assertEqual(d['active_speed'],74.2);self.assertTrue(d['is_active']);self.assertFalse(d['is_recent']);self.assertEqual(d['active_model'],'flash')
 def test_kv_speed_feeds_desktop_live_fields(self):
  res={'desktop':{'online':True,'is_active':False},'kv':{'online':True,'is_active':True,'active_speed':42.5,'is_recent':False,'active_model':'qwen3.8-27b'}}
  a.apply_kv_speed(res)
  self.assertEqual((res['desktop']['active_speed'],res['desktop']['active_model'],res['desktop']['active_engine']),(42.5,'qwen3.8-27b','kvllama'))
  busy={'desktop':{'online':True,'is_active':True,'active_speed':200,'active_model':'gemma'},'kv':{'online':True,'is_active':True,'active_speed':40}}
  a.apply_kv_speed(busy); self.assertEqual(busy['desktop']['active_speed'],200)
  idle={'desktop':{'online':True,'is_active':False},'kv':{'online':True,'is_active':False}}
  a.apply_kv_speed(idle); self.assertNotIn('active_speed',idle['desktop'])
 def test_strata_speed_held_briefly_then_cleared(self):
  with patch.object(a,'_strata_hold',{}):
   with patch.object(a,'fetch',return_value={'live':{'tok_s':70.0}}):self.assertEqual(a.strata_live(8088,1000),(70.0,False))
   with patch.object(a,'fetch',return_value={'live':{'tok_s':None}}):
    self.assertEqual(a.strata_live(8088,1004),(70.0,True));self.assertIsNone(a.strata_live(8088,1006))
 def test_strata_speed_skipped_when_not_watching_or_llama_active(self):
  for until,active in ((0,False),(2000,True)):
   res={'desktop':{'online':True,'is_active':active,'active_speed':5},'strata':{'online':True,'loaded':True}}
   with patch.object(a,'_live_until',until),patch.object(a,'fetch',side_effect=AssertionError):a.apply_strata_speed(res,1000)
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
       patch.object(a,'desktop',return_value={'models':[],'online':True}),patch.object(a,'strata',return_value={'model':'m','loaded':False}), \
       patch.object(a,'kv',return_value={'models':[{'id':'qwen3.8-27b','state':'loaded'}],'active_speed':31.5,'is_active':True,'is_recent':False,'active_model':'qwen3.8-27b','live':True,'watchdog':None}):
   a.collect(1000)
   snap=a.snapshot()
  self.assertTrue(snap['kv']['online']);self.assertEqual(snap['kv']['active_model'],'qwen3.8-27b');self.assertEqual(snap['kv']['active_speed'],31.5)
  self.assertTrue(snap['desktop']['online']);self.assertEqual(snap['desktop']['models'],[])
  with patch.object(a,'_latest',snap),patch.object(a,'_last_poll',0),patch.object(a,'webui',return_value={}), \
       patch.object(a,'desktop',return_value={'models':[]}),patch.object(a,'strata',return_value={'model':'m','loaded':False}), \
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

class InkTests(unittest.TestCase):
 def setUp(self):
  ink_clean={'token_samples':[],'last_speed':None,'last_active_at':0,'last_active_model':None,'last_slot_check':0,'stuck':None,'watchdog':{}}
  for name,val in (('_live_until',0),('_ink_state',ink_clean)):
   p=patch.object(a,name,val);p.start();self.addCleanup(p.stop)
 def test_models_parses_ninfer_max_context(self):
  out=a.models({'data':[{'id':'inkling-2-mini','status':{'value':'unloaded','args':['--max-context','32768','--spec','dspark']}}]})
  self.assertEqual(out[0]['context_tokens'],32768)
  self.assertEqual(out[0]['context_source'],'configured')
 def test_ink_polls_8093_and_skips_token_watchdog_without_next_token(self):
  from unittest.mock import MagicMock
  cfg=MagicMock();cfg.read_text.return_value=json.dumps({'url':'http://192.168.0.12:8080/v1','token':'k'})
  def fetch(url,token=None):
   if url.endswith('/models'):return {'data':[{'id':'inkling-2-mini','status':{'value':'loaded','args':['--max-context','32768']}}]}
   return [{'id':0,'is_processing':True,'n_ctx':32768}]
  with patch.object(a,'CONFIG',cfg),patch.object(a,'fetch',side_effect=fetch),patch.object(a,'unload') as un:
   with patch('time.time',return_value=10000):
    a.request_live(30);r1=a.ink()
   with patch('time.time',return_value=10400):
    r2=a.ink()
  self.assertTrue(r1['is_active']);self.assertEqual(r1['active_model'],'inkling-2-mini')
  self.assertEqual(r1['models'][0]['context_tokens'],32768)
  un.assert_not_called()
  self.assertIsNone(r2['watchdog'])
