import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'nightly'))
import qwen_context as c

class ContextTests(unittest.TestCase):
    def build(self,prompt,t=None,snapshot=None,storage=None):
        return c.build(prompt,storage or {},t or {},snapshot or {},1000,{'disks':[]})
    def test_missing_future_failed_and_stale_sources_hide_values(self):
        for data in ({},{'last_success_at':1001},{'last_success_at':800},{'last_success_at':1000,'error':'failed'}):
            data.update(cpu=99,ram_used_gb=999)
            source=self.build('proxmox',{'pve':data})['sources']['hosts']['pve']
            self.assertFalse(source['fresh']);self.assertNotIn('cpu',source)
    def test_actual_guest_values_survive_nested_projection(self):
        data={'online':True,'last_success_at':1000,'guests':[{'name':'test','status':'running','ram_mb':512,'secret':'no'}]}
        g=self.build('guests',{'pve':data})['sources']['hosts']['pve']['guests'][0]
        self.assertEqual(g['ram_mb'],512);self.assertNotIn('secret',g)
    def test_private_fields_and_log_secrets_excluded(self):
        t={'pve':{'online':True,'last_success_at':1000,'token':'private'},'wan':{'ip':'private-ip'}}
        snap={'generated_at':1000,'groups':[{'host':'test','message':'password=hunter2 error','token':'private'}]}
        evidence=self.build('proxmox logs',t,snap)
        raw=str(evidence)
        for value in ('hunter2','private-ip',"'token':"):self.assertNotIn(value,raw)
        self.assertIn('[redacted]',raw)
    def test_history_gaps_are_not_zero(self):
        result=c.trend([{'ts':1,'read_bps':None},{'ts':2,'read_bps':4}], 'read_bps')
        self.assertEqual(result['read_bps']['mean'],4)
        self.assertEqual(result['read_bps']['samples'],1)
    def test_question_selects_sources(self):
        self.assertIn('logs',c.topics('Why did filebrowser fail?'))
        self.assertIn('downloads',c.topics('Why is SAB slow?'))
        self.assertIn('ai',c.topics('Gemma context and VRAM?'))
    def test_c200_host_context_carries_temps_and_capacity(self):
        # SPEC-c200-temps-20261203: the nightly reviewer must be able to answer "is the C200 hot?" from context.
        fleet = {'observed_at': 1000, 'c200': {'online': True, 'ip': '192.168.0.5', 'uptime_s': 24170,
                 'load': [0.11, 0.62, 4.16], 'ram_pct': 8.5, 'disk_pct': 6, 'sda_temp_c': 53.0, 'sdb_temp_c': 50.0,
                 'max_hdd_temp_c': 53.0, 'board_temp_c': 49.0, 'soc_temp_c': 70.4, 'token': 'private'}}
        source = c.build('is the C200 drive temperature OK?', {}, {}, {}, 1000, {'disks':[]}, fleet=fleet)['sources']['hosts']['c200']
        # Freshness for fleet-derived hosts is the gate itself (observed_at within 180 s), like orangepi: no key.
        self.assertEqual((source['online'], source['ip']), (True, '192.168.0.5'))
        self.assertEqual((source['sda_temp_c'], source['sdb_temp_c'], source['board_temp_c'], source['soc_temp_c'],
                          source['disk_pct']), (53.0, 50.0, 49.0, 70.4, 6))
        self.assertIn('Btrfs RAID1', source['role'])
        # Part 5: the alert thresholds the agent has to quote back sit in the same facts string, so a question about
        # "is 59 C on sda a problem?" is answerable without guessing.
        for threshold in ('>=58 degC warn', '>=60 crit', 'SoC >=85 crit', '>=90% crit', '3 reads in a row'):
            self.assertIn(threshold, source['role'])
        # clean() clamps strings at 400 chars: if the facts outgrow that, the thresholds are what gets cut, so pin it.
        self.assertLessEqual(len(source['role']), 400)
        self.assertTrue(source['role'].endswith('in a row.'), source['role'][-40:])
        # The word 'token' appears in a recorded config fact, so check the field form and the value, like the
        # privacy test above: pick() has no token in its allow-list.
        built = str(c.build('is the C200 drive temperature OK?', {}, {}, {}, 1000, {'disks':[]}, fleet=fleet))
        for secret in ("'token'", 'private'):
            self.assertNotIn(secret, built)
        self.assertIn('hosts', c.topics('is the C200 drive temperature OK?'))

    def test_pruning_explicit_and_eventually_terminates(self):
        ev=self.build('proxmox disk network services')
        for i in range(30):
            if not c.reduce_evidence(ev):break
        else:self.fail('pruning did not terminate')
        self.assertTrue(ev['budget_omissions']);self.assertEqual(len(ev['sources']),1)
    def test_no_live_log_read_claim_on_missing_snapshot(self):
        source=self.build('errors')['sources']['logs']
        self.assertFalse(source['fresh']);self.assertNotIn('groups',source)
    def test_snapshot_coverage_is_visible(self):
        source=self.build('errors',snapshot={'generated_at':1000,'coverage_limited':True,'distinct_groups':15,'groups':[]})['sources']['logs']
        self.assertTrue(source['coverage_limited']);self.assertEqual(source['groups_not_included'],15)
    def test_historical_failure_kept_separate_from_measured_recovery(self):
        snap={'generated_at':1000,'groups':[{'host':'utilities','message':'filebrowser.service: failed','last_at':900,'first_at':800}]}
        services={'utilities/filebrowser.service':{'observed_at':1000,'active_since':950,'load':'loaded','active':'active','sub':'running'}}
        ev=c.build('logs',{}, {},snap,1000,{'disks':[]},services)
        group=ev['sources']['logs']['groups'][0]
        check=ev['sources']['live_service_checks']['checks'][0]
        self.assertEqual(check['state'],'running_again')
        self.assertNotIn('current_service',group)
        self.assertEqual(group['last_at'],'1970-01-01T00:15:00+00:00')
    def test_service_recovery_does_not_select_backup_or_match_unraid(self):
        self.assertNotIn('recovery',c.topics('FileBrowser service recovery after warnings on Unraid'))
        self.assertIn('recovery',c.topics('Did the backup succeed?'))


class FleetSourceTests(unittest.TestCase):
    FLEET={'observed_at':990,'guests':[{'vmid':102,'name':'utilities','status':'running','failed_units':[],
            'mounts':[{'path':'/mnt/UNRAID','state':'stale'},{'path':'/mnt/NAS','state':'ok'}]},
           {'vmid':113,'name':'memos','status':'running','failed_units':['tmp.mount'],'mounts':[]}],
           'containers':[{'name':'zurg','state':'running','status':'Up 2 days'},{'name':'Bench','state':'exited','status':'Exited (0)'}],
           'updates':{'checked_at':900,'pending':[{'name':'kasm','kind':'LXC','detail':'1 package'}],'failed':[],'manual':[]}}

    def build(self,prompt,fleet):
        return c.build(prompt,{},{},{},1000,{'disks':[]},None,fleet)

    def test_filebrowser_stale_question_gets_mount_state(self):
        ev=self.build('Does my filebrowser unraid have a stale handle?',self.FLEET)
        mounts=ev['sources']['mounts']
        self.assertTrue(mounts['fresh'])
        self.assertEqual(mounts['guests'],[{'vmid':102,'name':'utilities','mounts':self.FLEET['guests'][0]['mounts']}])
        self.assertTrue(any('FileBrowser runs natively in LXC 102' in f for f in ev['recorded_configuration']['facts']))

    def test_units_containers_updates_selected_by_question(self):
        self.assertIn('tmp.mount',str(self.build('any failed systemd units?',self.FLEET)['sources']['units']))
        self.assertIn('Bench',str(self.build('which docker containers are stopped?',self.FLEET)['sources']['containers']))
        self.assertEqual(self.build('what needs an update?',self.FLEET)['sources']['updates']['pending'][0]['name'],'kasm')

    def test_stale_or_missing_fleet_withholds_values(self):
        old=dict(self.FLEET,observed_at=500)
        mounts=self.build('stale mount?',old)['sources']['mounts']
        self.assertFalse(mounts['fresh']);self.assertNotIn('guests',mounts)
        self.assertFalse(self.build('stale mount?',None)['sources']['mounts']['fresh'])
