import unittest
from unittest.mock import patch
import tempfile
import time
from pathlib import Path
import json
import host_probe as h

class CoverageTests(unittest.TestCase):
    def guests(self):
        return [dict(vmid=100,name='one',type='lxc',node='n1',status='running'),dict(vmid=101,name='two',type='qemu',node='n2',status='stopped'),dict(vmid=102,name='template',type='qemu',node='n1',template=1)]
    def test_disabled_job_does_not_count_stopped_guest_still_in_scope(self):
        result=h.backup_coverage(self.guests(),[{'enabled':1,'vmid':'100'},{'enabled':0,'vmid':'101'}])
        self.assertEqual((result['covered'],result['total']),(1,2))
        self.assertEqual(result['uncovered'][0]['vmid'],101)
    def test_all_exclusions_and_node_constraints(self):
        result=h.backup_coverage(self.guests(),[{'all':1,'exclude':'101'}])
        self.assertEqual(result['covered'],1)
        result=h.backup_coverage(self.guests(),[{'all':1,'node':'n2'}])
        self.assertEqual(result['uncovered'][0]['vmid'],100)
    def test_multiple_jobs_whitespace_delimiters_and_no_double_count(self):
        result=h.backup_coverage(self.guests(),[{'vmid':'100 101'},{'vmid':'100,101'}])
        self.assertEqual(result['covered'],2);self.assertEqual(result['uncovered'],[])
    def test_empty_jobs_proves_all_uncovered(self):
        self.assertEqual(len(h.backup_coverage(self.guests(),[])['uncovered']),2)
    def test_empty_inventory_and_unknown_selector_never_claim_success(self):
        for guests,jobs in [([],[]),(self.guests(),[{'pool':'unknown'}]),(self.guests(),[{}])]:
            with self.assertRaises(ValueError):h.backup_coverage(guests,jobs)
    def test_job_success_and_failed_coverage_read_are_independent(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(h.subprocess,'check_output',side_effect=[json.dumps([{'endtime':10,'status':'OK'}]),'[]',OSError('no inventory')]):
            result=h.backup(Path(folder)/'cache')
        self.assertEqual(result['latest']['status'],'OK')
        self.assertEqual(result['coverage']['status'],'unknown')

class RestoreDrillTests(unittest.TestCase):
    """The probe's projection of the drill's last.json: pass, failed target, stale, and no report."""
    def write(self,folder,body):
        path=Path(folder)/'last.json'
        path.write_text(body if isinstance(body,str) else json.dumps(body))
        return path
    def test_pass_projection_counts_only_required_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            path=self.write(folder,{'ok':True,'timestamp':int(time.time()),'duration_s':4.4,'targets':[
                {'target':'router-config','required':True,'passed':True,'archive':'router-20261210.tgz','age_s':34923,'size_bytes':475405,'detail':'5 key files present'},
                {'target':'pihole-rsync-archive','required':False,'passed':False,'detail':'job looks retired'}]})
            d=h.restore_drill(path)
            self.assertEqual((d['ok'],d['total'],d['passed'],d['required'],d['failed_required'],d['stale']),(True,2,1,1,0,False))
            self.assertEqual(d['targets'][0]['archive'],'router-20261210.tgz')
            self.assertEqual(d['duration_s'],4.4)
    def test_failed_required_target_and_stale_report_are_visible(self):
        with tempfile.TemporaryDirectory() as folder:
            path=self.write(folder,{'ok':False,'timestamp':int(time.time()-36*86400),'targets':[
                {'target':'vzdump-stream','required':True,'passed':False,'detail':'zstd -t failed'},
                {'target':'router-config','required':True,'passed':True}]})
            d=h.restore_drill(path)
            self.assertEqual((d['ok'],d['failed_required'],d['passed'],d['stale']),(False,1,1,True))
            self.assertEqual(d['targets'][0]['detail'],'zstd -t failed')
    def test_no_report_broken_report_and_oversized_report_are_none(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(h.restore_drill(Path(folder)/'absent.json'))
            self.assertIsNone(h.restore_drill(self.write(folder,'{not json')))
            self.assertIsNone(h.restore_drill(self.write(folder,'5')))
            path=self.write(folder,{'ok':True,'timestamp':1,'targets':[]})
            path.write_text(json.dumps({'ok':True,'timestamp':1,'pad':'x'*70000}))
            self.assertIsNone(h.restore_drill(path))
