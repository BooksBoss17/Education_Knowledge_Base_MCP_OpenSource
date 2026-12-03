import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'TOOLS/runtime_manager/src'))

from ekb_model_runtime.run_manager.adaptive_dispatch import GIB, MIB, capacity, decide


def host(cores=8, physical=32, commit=64, busy=10):
    return dict(cpu_logical=cores, cpu_busy_pct=busy, total_physical_bytes=physical*GIB,
                physical_free_bytes=(physical//2)*GIB, commit_limit_bytes=commit*GIB,
                commit_headroom_bytes=(commit//2)*GIB, sample_epoch=100)


def gpu(count=1):
    return dict(gpu_count=count, gpu_uuid="GPU-fake", mapping_supported=count==1,
                gpu_total_bytes=8*GIB, gpu_free_bytes=7*GIB)


def job(kind, ram_mib, gpu_mib=0):
    return dict(resource_kind=kind, gpu_key="GPU:0", requirement=dict(
        extra_private_bytes=ram_mib*MIB, extra_physical_bytes=ram_mib*MIB, extra_gpu_mib=gpu_mib))


def test_device_dependent_limits_and_busy_host():
    assert capacity(host(8),gpu(),[])["suggested_agent_limit"]==3
    assert capacity(host(2),gpu(),[])["suggested_agent_limit"]==1
    assert capacity(host(4),{},[])["suggested_agent_limit"]==2
    assert capacity(host(8,busy=88),gpu(),[])["local_worker_limit"]==0
    assert capacity(host(8,busy=73),gpu(),[])["local_worker_limit"]==1
    assert capacity(host(8,busy=None),{},[])["suggested_agent_limit"]==0
    assert capacity({}, {}, [])["suggested_agent_limit"]==0
    assert capacity(dict(host(),physical_free_bytes=MIB),gpu(),[])["suggested_agent_limit"]==0
    assert capacity(dict(host(),commit_headroom_bytes=MIB),gpu(),[])["local_worker_limit"]==0


def test_gpu_and_cpu_can_overlap_and_exit_pending_gpu_blocks_only_gpu():
    matrix=gpu()
    running=[{**job("gpu",1024,2048),"state":"INTERRUPTED"}]
    cap=capacity(host(),matrix,running)
    assert decide(job("cpu",512),running,cap,matrix)[0]=="ADMIT"
    assert decide(job("gpu",512,2048),running,cap,matrix)[1]=="GPU_IN_USE_OR_EXIT_PENDING"
    assert decide(job("gpu",512,2048),[],capacity(host(),{},[]),{})[0]=="WAIT"


def test_cpu_only_and_unverified_gpu_mapping():
    machine=host()
    assert decide(job("cpu",512),[],capacity(machine,{},[]),{})[0]=="ADMIT"
    for card in (gpu(2),dict(gpu(),mapping_supported=False)):
        assert decide(job("gpu",512,128),[],capacity(machine,card,[]),card)[1]=="GPU_MAPPING_UNCONFIRMED"
    assert decide(job("cpu",512,128),[],capacity(machine,gpu(),[]),gpu())[0]=="CAPACITY_INSUFFICIENT"


def test_registered_local_model_slot_serializes_cpu_jobs_only_when_shared():
    programs={"embedding":{"exclusive_slot":"qwen"},"lexical":{}}
    candidate={**job("cpu",512),"program_id":"embedding"}
    active=[{**candidate,"state":"RUNNING"}]
    cap=capacity(host(),gpu(),active)
    assert decide(candidate,active,cap,gpu(),programs)==("WAIT","REGISTERED_MODEL_SLOT_IN_USE")
    assert decide({**candidate,"program_id":"lexical"},active,cap,gpu(),programs)[0]=="ADMIT"
    assert decide(candidate,[],cap,gpu(),programs)[0]=="ADMIT"


def test_desktop_gpu_waits_for_preload_margin_before_launch():
    programs={"encoder":{"preload_gpu_mib":13312,"preload_ram_mib":16384}}
    card=dict(gpu(),gpu_total_bytes=16*GIB,gpu_free_bytes=12*GIB)
    machine=dict(host(),total_physical_bytes=64*GIB,physical_free_bytes=40*GIB)
    request={**job("gpu",512,4096),"program_id":"encoder"}
    cap=capacity(machine,card,[])
    assert decide(request,[],cap,card,programs)==("WAIT","MODEL_PRELOAD_HEADROOM")
    assert decide(request,[],cap,dict(card,gpu_free_bytes=14*GIB),programs)[0]=="ADMIT"


def test_reserve_only_unconsumed_memory_and_vram_margin():
    running=job("gpu",4096,2048)
    running["latest_observation"]={"owned_private_bytes":3*GIB,"owned_working_bytes":GIB}
    machine=host()
    idle=capacity(machine,gpu(),[])
    active=capacity(machine,gpu(),[running])
    assert idle["available_commit_budget_bytes"]-active["available_commit_budget_bytes"]==GIB
    assert idle["available_physical_budget_bytes"]-active["available_physical_budget_bytes"]==3*GIB
    assert decide(job("cpu",10000),[running],active,gpu())[1]=="PHYSICAL_MEMORY_RESERVED"
    card=dict(gpu(),gpu_free_bytes=2*GIB)
    assert decide(job("gpu",512,1536),[],capacity(machine,card,[]),card)[1]=="DESKTOP_VRAM_RESERVE"
    assert decide(job("gpu",512,8192),[],capacity(machine,gpu(),[]),gpu())[0]=="CAPACITY_INSUFFICIENT"


def test_receipt_counts_observed_zero_and_omits_missing_metrics():
    from ekb_model_runtime.run_manager.daemon import record_resource_sample

    summary = {"samples": 0}
    record_resource_sample(summary, {"group_current_bytes": 14, "physical_free_bytes": None})
    assert summary == {"samples": 1, "sampled_peak_group_current_bytes": 14}
    record_resource_sample(summary, {"gpu_used_bytes": 0, "physical_free_bytes": 0})
    assert summary["sampled_peak_gpu_used_bytes"] == summary["sampled_min_physical_free_bytes"] == 0
    record_resource_sample(summary, {"gpu_used_bytes": 22, "physical_free_bytes": 18})
    record_resource_sample(summary, {"gpu_used_bytes": None})
    assert summary["sampled_peak_gpu_used_bytes"] == 22
    assert summary["sampled_min_physical_free_bytes"] == 0
    assert "sampled_min_commit_headroom_bytes" not in summary
    assert "sampled_peak_group_working_bytes" not in summary
