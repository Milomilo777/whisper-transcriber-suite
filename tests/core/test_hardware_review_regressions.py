"""Hardware review regressions: native liveness and safe persisted CPU choices."""
import sys
import threading
from types import SimpleNamespace

import pytest
from core import hardware as hw
from app.widgets import hardware_wizard as ui
from tests.timing import HANG_TIMEOUT

@pytest.mark.parametrize('config',[{'device':'auto','compute_type':'float16'},{'device':'auto','compute_type':'int8_float16'},{'device':'cpu','compute_type':'float16'}])
def test_cpu_route_never_inherits_gpu_only_precision(monkeypatch,config):
 monkeypatch.setattr(hw,'device_choice_from_hardware_file',lambda:None)
 monkeypatch.setattr(hw,'cuda_status',lambda:hw.CudaStatus(False,False))
 assert hw.detect_device_for(config)==('cpu','int8')

@pytest.mark.parametrize('compute_type',['int8','int8_float32','float32','auto','default'])
def test_cpu_route_preserves_portable_precision(monkeypatch,compute_type):
 assert hw.detect_device_for({'device':'cpu','compute_type':compute_type})==('cpu',compute_type)

@pytest.mark.parametrize('status',[None,SimpleNamespace(gpu_present=False,inconclusive=True)])
def test_unpicked_cpu_after_unknown_probe_is_not_persisted(monkeypatch,status):
 saved=[];closed=[]
 monkeypatch.setattr(hw,'save_hardware_choice',lambda tier:saved.append(tier))
 wizard=SimpleNamespace(_selected_idx=0,_tiers=[hw.Tier('cpu_int8','CPU','cpu','int8')],_cuda_status=status,_user_picked=False,app=None,_on_close=lambda:closed.append(True))
 ui.HardwareWizard._save_and_close(wizard)
 assert saved==[] and closed==[True]

def test_explicit_cpu_after_unknown_probe_is_kept(monkeypatch):
 saved=[]
 monkeypatch.setattr(hw,'save_hardware_choice',lambda tier:saved.append(tier))
 wizard=SimpleNamespace(_selected_idx=0,_tiers=[hw.Tier('cpu_int8','CPU','cpu','int8')],_cuda_status=None,_user_picked=True,app=None,_on_close=lambda:None)
 ui.HardwareWizard._save_and_close(wizard)
 assert len(saved)==1

def test_status_exception_stays_inconclusive(monkeypatch):
 def explode():raise RuntimeError('synthetic diagnostic failure')
 monkeypatch.setattr(hw,'_cuda_status',explode)
 assert getattr(hw.cuda_status(),'inconclusive',False) is True

def test_wizard_native_probe_is_not_executed_in_parent(monkeypatch):
 status=hw.CudaStatus(False,False)
 monkeypatch.setattr(hw,'probe_hardware_snapshot',lambda:([hw.Tier('cpu_int8','CPU','cpu','int8')],status),raising=False)
 def native_block():
  pytest.fail('A parent GIL-holding native probe bypassed the child boundary')
 monkeypatch.setattr(hw,'cuda_status',native_block)
 monkeypatch.setattr(hw,'probe_tiers',lambda *_:[])
 box=ui._ProbeBox(seq=1)
 ui._run_reprobe_worker(threading.Lock(),box,1)
 assert box.result is not None and box.result[2] is status


def test_the_folder_of_a_probe_cut_off_by_the_exit_goes_with_the_next_one(tmp_path, monkeypatch):
    import os
    import time
    from core import hardware_probe as probe

    for name in ("wts-hardware-probe-old", "wts-hardware-probe-new", "other-old"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "request.json").write_text("{}", encoding="utf-8")
        if name.endswith("-old"):
            os.utime(tmp_path / name, (time.time() - 7200,) * 2)
    monkeypatch.setattr(probe.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(probe, "_run_command", lambda *_args, **_options: {})
    assert probe.query("cuda") == {}
    # The new one can belong to a second window that is still looking.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["other-old", "wts-hardware-probe-new"]


def test_disposable_child_bounds_native_gil_hold(tmp_path,monkeypatch):
 import subprocess
 from core import hardware_probe as probe
 code=("import ctypes;ctypes.PyDLL('kernel32').Sleep(3000)" if sys.platform=='win32' else "import ctypes;ctypes.PyDLL(None).sleep(3)")
 waits=[]
 children=[]
 wait=subprocess.Popen.wait
 def observe(child,timeout=None):
  waits.append(timeout)
  children.append(child)
  return wait(child,timeout=timeout)
 monkeypatch.setattr(subprocess.Popen,'wait',observe)
 with pytest.raises(subprocess.TimeoutExpired):
  probe._run_command([sys.executable,'-c',code],tmp_path/'result.json',0.05)
 assert waits[0]==0.05
 # Exit code 0 would mean the hold ran to its end instead of being killed.
 assert children[0].returncode not in (None,0)

def test_child_failure_is_not_a_cpu_verdict(tmp_path):
 from core import hardware_probe as probe
 with pytest.raises(RuntimeError):probe._run_command([sys.executable,'-c','raise SystemExit(3)'],tmp_path/'result.json',HANG_TIMEOUT)

def test_missing_child_result_is_not_a_cpu_verdict(tmp_path):
 from core import hardware_probe as probe
 with pytest.raises(FileNotFoundError):probe._run_command([sys.executable,'-c','pass'],tmp_path/'result.json',HANG_TIMEOUT)

def test_isolated_timeout_is_inconclusive_and_cpu_opt_in(monkeypatch):
 from core import hardware_probe as probe
 def fail(*args,**kwargs):raise TimeoutError('synthetic stall')
 monkeypatch.setattr(probe,'query',fail)
 tiers,status=hw.probe_hardware_snapshot()
 assert [tier.device for tier in tiers]==['cpu'] and status.inconclusive
 assert hw.isolated_cuda_status().inconclusive


@pytest.mark.parametrize("first_operation", ["cuda", "snapshot"])
def test_overlapping_cuda_check_shares_the_running_verdict(monkeypatch, first_operation):
    from concurrent.futures import ThreadPoolExecutor
    from core import hardware_probe as probe

    entered, release, checking = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def run(command, result, timeout, **kwargs):
        calls.append(command[-2])
        entered.set()
        assert release.wait(HANG_TIMEOUT)
        return {"cuda": {"usable": True, "gpu_present": True}, "tiers": []}

    def check():
        checking.set()
        return hw.isolated_cuda_status()

    monkeypatch.setattr(probe, "_run_command", run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(probe.query, first_operation)
        try:
            assert entered.wait(HANG_TIMEOUT)
            second = pool.submit(check)
            assert checking.wait(HANG_TIMEOUT)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.35)
        finally:
            release.set()
        assert first.result(timeout=HANG_TIMEOUT)["cuda"]["usable"]
        assert second.result(timeout=HANG_TIMEOUT).usable
    assert calls == [first_operation]
    # A recheck after the probe finishes must see fresh hardware.
    assert hw.isolated_cuda_status().usable
    assert calls == [first_operation, "cuda"]


def test_device_probe_waits_for_unrelated_diagnostics(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from core import hardware_probe as probe
    from tests.timing import ObservedLock

    lock = ObservedLock(threading.Lock())
    monkeypatch.setattr(probe, "_PROBE_LOCK", lock)
    calls = []

    def run(command, result, timeout, **kwargs):
        calls.append(command[-2])
        return {"device": "cuda"}

    monkeypatch.setattr(probe, "_run_command", run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock:
            device = pool.submit(probe.query, "device", request={"device": "auto"})
            device.add_done_callback(lambda _: lock.blocked.set())
            assert lock.blocked.wait(HANG_TIMEOUT)
            assert not device.done()
            assert not calls
        assert device.result(timeout=HANG_TIMEOUT) == {"device": "cuda"}
    assert calls == ["device"]


def test_saved_cpu_precision_is_normalized_before_loading(monkeypatch):
 monkeypatch.setattr(hw,'device_choice_from_hardware_file',lambda:('cpu','float16'))
 assert hw.detect_device_for({'device':'auto'})==('cpu','int8')


def test_failed_child_kill_has_no_implicit_unbounded_wait(monkeypatch,tmp_path):
 import subprocess
 from core import hardware_probe as probe
 from core import _proc
 class Child:
  pid=123
  def __enter__(self):return self
  def __exit__(self,*args):raise AssertionError('Popen context would wait without a deadline')
  def wait(self,timeout=None):
   assert timeout is not None
   raise subprocess.TimeoutExpired('synthetic',timeout)
  def poll(self):return None
 child=Child()
 monkeypatch.setattr(probe,'_UNREAPED_PROCESS',None,raising=False)
 monkeypatch.setattr(probe.subprocess,'Popen',lambda *args,**kw:child)
 monkeypatch.setattr(_proc,'kill_process_tree',lambda *args,**kw:None)
 with pytest.raises(subprocess.TimeoutExpired):probe._run_command(['synthetic'],tmp_path/'result',0.01)
 assert probe._UNREAPED_PROCESS is child
 with pytest.raises(RuntimeError,match='finishing'):probe.query('cuda')
