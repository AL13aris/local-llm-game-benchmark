"""CPU-only mocked checks. Never launch UE, llama.cpp, nvidia-smi or Excel."""
import contextlib
import copy
import io
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import export_matrix
import landscape_guard as guard
import load_scene
import model_server
import run_all_models as base
import run_matrix as matrix

ROOT = pathlib.Path(__file__).resolve().parents[1]


class LandscapeSkipTests(unittest.TestCase):
    def setUp(self):
        validation=ROOT/'Saved/Validation';validation.mkdir(parents=True,exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='LandscapeSkipFixture_',dir=validation)
        self.folder = pathlib.Path(self.temp.name)
        shutil.copytree(ROOT/'Config',self.folder/'Config')
        self.no_launch = patch.object(subprocess,'Popen',side_effect=AssertionError('External process forbidden'))
        self.no_launch.start()

    def tearDown(self):
        self.no_launch.stop()
        self.temp.cleanup()

    def test_explicit_log_and_split_write(self):
        monitor=guard.LandscapeGuard(self.folder,{})
        log=self.folder/'engine.log'
        with patch.object(guard,'read_gpu_memory',return_value=None):
            log.write_text('LogStreaming: Texture streaming pool over budget',encoding='utf-8')
            monitor.check()  # A configured texture pool limit is not device exhaustion.
            with log.open('a') as stream:stream.write('\nVideo memory has been exha')
            monitor.check()
            with log.open('a') as stream:stream.write('usted (2048 MB over budget)')
            with self.assertRaises(base.ModelProblem) as error:monitor.check()
        self.assertEqual(error.exception.status,'SkippedLandscapeVRAM')
        self.assertTrue(base.read_json(self.folder/'landscape_skip.json')['no_llm_requests'])

    def test_sustained_pressure_and_reset(self):
        high=dict(uuid='GPU-TEST',used_mib=990,total_mib=1000)
        monitor=guard.LandscapeGuard(self.folder,{})
        with patch.object(guard.time,'monotonic',side_effect=[0,2,3,4,9]),patch.object(guard,'read_gpu_memory',side_effect=[high,high,None,high,high]):
            for _ in range(4):monitor.check()
            with self.assertRaises(base.ModelProblem) as error:monitor.check()
        self.assertEqual(error.exception.status,'SkippedLandscapeVRAMPressure')
        proof=base.read_json(self.folder/'landscape_skip.json')
        self.assertEqual(proof['evidence']['observed_seconds'],5)

    def test_ready_scene_not_skipped_by_pressure(self):
        (self.folder/'load').mkdir();(self.folder/'load/READY').touch()
        monitor=guard.LandscapeGuard(self.folder,{})
        with patch.object(guard.time,'monotonic',side_effect=[0,9]),patch.object(guard,'read_gpu_memory',return_value=dict(uuid='GPU',used_mib=100,total_mib=100)):
            monitor.check();monitor.check()
        self.assertFalse((self.folder/'landscape_skip.json').exists())

    def test_missing_multiple_or_invalid_gpu_not_guessed(self):
        with patch.object(guard.shutil,'which',return_value='FAKE-NOT-EXECUTED'),patch.object(subprocess,'run') as run:
            for text in ['GPU0,99,100\nGPU1,99,100','GPU0,N/A,100','GPU0,101,100','GPU0,nan,100']:
                run.return_value=SimpleNamespace(stdout=text)
                self.assertIsNone(guard.read_gpu_memory())
            run.return_value=SimpleNamespace(stdout='GPU0,98,100')
            self.assertEqual(guard.read_gpu_memory()['used_mib'],98)

    def test_start_timeout_stops_only_owned_scene(self):
        plan=base.read_json(ROOT/'Config/BenchmarkMatrix.json')
        entry=copy.deepcopy(plan['conditions'][6])
        args=SimpleNamespace(verification_headless=False)
        engine=SimpleNamespace(pid=123,returncode=None,poll=lambda:None)
        with patch.object(subprocess,'Popen',return_value=engine),patch.object(load_scene,'game_command',return_value=['NOT-EXECUTED']),patch.object(guard.LandscapeGuard,'check'),patch.object(load_scene.time,'monotonic',side_effect=[0,121]),patch.object(load_scene,'read_load_heartbeat',side_effect=OSError('TEST no heartbeat')),patch.object(load_scene,'stop') as stop:
            with self.assertRaises(base.ModelProblem) as error:
                load_scene.start(args,ROOT,plan,entry,self.folder,lambda:None,None)
        self.assertEqual(error.exception.status,'SkippedLandscapeLoadTimeout')
        stop.assert_called_once_with(engine,self.folder,timeout=2)

    def test_preflight_advances_and_unrelated_errors_propagate(self):
        plan=base.read_json(ROOT/'Config/BenchmarkMatrix.json')
        conditions=copy.deepcopy(plan['conditions'][6:8])
        def fail(a,r,p,entry,d,*rest):
            guard.LandscapeGuard(d,{}).fail('SkippedLandscapeVRAM','TEST simulated VRAM shortage',dict(test_fixture=True))
        with patch.object(load_scene,'start',side_effect=fail) as start:
            results=load_scene.preflight_landscapes(None,ROOT,plan,self.folder,lambda:None,conditions)
        self.assertEqual(start.call_count,2)
        self.assertTrue(all(r['status']=='SkippedLandscapeVRAM' and not r['qualified'] for r in results))
        other=self.folder/'other';other.mkdir()
        with patch.object(load_scene,'start',side_effect=base.ModelProblem('MapNotReady','TEST')):
            with self.assertRaises(base.ModelProblem):
                load_scene.preflight_landscapes(None,ROOT,plan,other,lambda:None,conditions[:1])

    def test_orchestration_next_condition_next_model_and_blank_export(self):
        registry=base.read_json(ROOT/'Config/BenchmarkModels.json')
        registry['models']=registry['models'][:2];registry['testFixture']=True
        plan=base.read_json(ROOT/'Config/BenchmarkMatrix.json')
        model_visits=[];condition_visits=[];exports=[]
        base.save_json(self.folder/'registry.json',registry)
        base.save_json(self.folder/'plan.json',plan)
        class Server:
            def __init__(self,a,r,reg,model,*rest):model_visits.append(model['id'])
            def start(self):return self
            def close(self):pass
        def prepare(a,r,m,f,v,reg,p,d,c):
            out=d/'export';out.mkdir();base.save_json(out/'cases.json',dict(tasks=[]))
            return out,{},[]
        def condition(a,r,reg,p,m,exe,sargs,export,config,d,entry,cancel,server_owner=None):
            condition_visits.append((m['id'],entry['id']))
            if m['id']==registry['models'][0]['id'] and entry['id']=='L_TOWER_MEDIUM':
                raise base.ModelProblem('SkippedLandscapeVRAMPressure','TEST pressure after model load')
            entry.update(status='Completed',ended_utc=base.utc(),sent=100,succeeded=100)
        def calibration(*args):
            skipped=dict(plan['conditions'][6],status='SkippedLandscapeVRAM',detail='TEST common preflight',qualified=False)
            return dict(landscapes=[skipped])
        def export(r,report,model,runtime):
            data=export_matrix.build_data(report,model);exports.append(data)
            out=pathlib.Path(model['directory'])/'metadata_only.json';base.save_json(out,data);return out
        output=io.StringIO()
        # Every external process/resource operation is mocked; the orchestration itself is real.
        with contextlib.ExitStack() as stack:
            for target,name,value in [
                (base,'check_unreal_closed',lambda:None),(base,'assert_port_free',lambda p:None),
                (base,'prepare_runtime',lambda *a:ROOT/'NOT-EXECUTED.exe'),
                (base,'ensure_model',lambda *a:(ROOT/'TEST.gguf','0'*64)),(base,'sha256',lambda *a:'0'*64),
                (base,'batch_lock',lambda *a:contextlib.nullcontext()),
                (matrix,'prepare_requests',prepare),(matrix,'run_condition',condition),
                (load_scene,'calibrate',calibration),(model_server,'ModelServer',Server),
                (export_matrix,'find_spreadsheet_runtime',lambda *a:None),(export_matrix,'export_model',export),
                (export_matrix,'export_comparison',lambda r,p,d,s:d/'NO-XLSX.xlsx')]:
                stack.enter_context(patch.object(target,name,value))
            import collect_system_info
            stack.enter_context(patch.object(collect_system_info,'collect_system_info',return_value=dict(pc_id='TEST',collection_status='Mocked')))
            stack.enter_context(patch.object(subprocess,'run',return_value=SimpleNamespace(stdout='MOCK',stderr='')))
            stack.enter_context(contextlib.redirect_stdout(output))
            code=matrix.main(['--project-root',str(self.folder),'--registry',str(self.folder/'registry.json'),'--plan',str(self.folder/'plan.json'),'--export'])
        self.assertEqual(code,0,output.getvalue())
        self.assertEqual(len(model_visits),2)
        self.assertEqual(len(exports),2)
        self.assertEqual(len(condition_visits),30)  # One common preflight exclusion per model.
        self.assertTrue(all(c!='L_TOWER_LOW' for _,c in condition_visits))
        self.assertIn((registry['models'][0]['id'],'L_TOWER_HIGH'),condition_visits)
        for index,data in enumerate(exports):
            skipped={'L_TOWER_LOW'}|({'L_TOWER_MEDIUM'} if index==0 else set())
            rows=[r for r in data['main'] if r[1] in skipped]
            self.assertEqual(len(rows),100*len(skipped))
            self.assertTrue(all(r[6]=='NotRun' and r[8]==0 and r[11] is None and r[12] is None for r in rows))
        summary=next((self.folder/'Saved/BenchmarkMatrices').glob('*/summary.json'))
        report=base.read_json(summary)
        self.assertEqual(report['progress']['percent'],100)
        self.assertEqual(report['progress']['actual_main'],2900)

    def test_plan_guard_validation(self):
        plan=base.read_json(ROOT/'Config/BenchmarkMatrix.json');matrix.validate_plan(plan)
        for key,value in [('loadTimeoutSeconds',0),('vramPressureRatio',float('nan')),('vramPressureSeconds',False)]:
            bad=copy.deepcopy(plan);bad['landscape'][key]=value
            with self.assertRaises(ValueError):matrix.validate_plan(bad)


if __name__=='__main__':
    unittest.main(verbosity=2)
