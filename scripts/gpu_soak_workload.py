"""Trusted GPU acceptance payload, executed only by the registered Windows owner."""
import csv
import gc
import json
import math
import shutil
import statistics
import subprocess
import time
import weakref

MIB = 1024**2
GIB = 1024**3


def validate_parameters(p):
    assert set(p) == {"seconds", "matrix_size", "allocator_bytes", "reserve_bytes",
                      "device_uuid", "sample_seconds", "thermal_pause_c", "thermal_stop_c"}
    assert type(p["seconds"]) is int and 30 <= p["seconds"] <= 3600
    assert p["matrix_size"] in (2048, 4096)
    assert p["allocator_bytes"] == 4*GIB and p["reserve_bytes"] >= 2*GIB
    assert isinstance(p["device_uuid"], str) and p["device_uuid"].startswith("GPU-")
    assert p["sample_seconds"] == 10
    assert 70 <= p["thermal_pause_c"] < p["thermal_stop_c"] <= 85


def telemetry(p):
    exe = shutil.which("nvidia-smi")
    assert exe, "nvidia-smi unavailable"
    r = subprocess.run([exe, "-i", p["device_uuid"],
        "--query-gpu=uuid,temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw",
        "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, check=True)
    rows = list(csv.reader(r.stdout.strip().splitlines()))
    assert len(rows) == 1 and rows[0][0].strip() == p["device_uuid"], "Device identity changed"
    row = rows[0]
    result = {"temperature_c": float(row[1]), "utilization_percent": float(row[2]),
              "device_used_bytes": int(row[3])*MIB, "device_total_bytes": int(row[4])*MIB}
    try: result["power_w"] = float(row[5])
    except ValueError: result["power_w"] = None
    assert all(math.isfinite(result[k]) for k in ("temperature_c", "utilization_percent"))
    assert result["temperature_c"] < p["thermal_stop_c"], "THERMAL_STOP"
    assert result["device_total_bytes"]-result["device_used_bytes"] >= p["reserve_bytes"], "GPU_RESERVE_LOST"
    return result


def run(p):
    validate_parameters(p)
    import torch
    assert torch.cuda.is_available() and torch.cuda.device_count() == 1
    torch.backends.fp32_precision = "ieee"
    torch.backends.cuda.matmul.fp32_precision = "ieee"
    torch.manual_seed(20261111)
    samples = []
    iterations = checks = pauses = 0
    denied = []
    start = None
    report = {"schema": "omc-gpu-soak/1", "scope": "ONE_DEVICE_OWNER_ALLOCATOR_LIMIT; NOT_DEVICE_WIDE_QUOTA",
              "parameters": p, "status": "RUNNING"}
    def verify_tensors(a, b, c, filler, pattern, index):
        n = a.shape[0]
        rows = (torch.arange(16, device="cuda")*(n//16)+index*17) % n
        cols = (torch.arange(16, device="cuda")*(n//16)+index*31) % n
        reference = a.index_select(0, rows).cpu().double() @ b.index_select(1, cols).cpu().double()
        actual = c.index_select(0, rows).index_select(1, cols).cpu().double()
        torch.testing.assert_close(actual, reference, rtol=2e-4, atol=3e-3)
        assert bool(torch.isfinite(c).all().item()), "Non-finite GEMM output"
        # Full owned-buffer verification in small temporary chunks under the same cap.
        for offset in range(0, filler.numel(), 128*MIB):
            assert bool((filler[offset:offset+128*MIB] == pattern).all().item()), "GPU memory pattern mismatch"
        x = torch.randn(32,64, requires_grad=True)
        w = torch.randn(64,32, requires_grad=True)
        gx = x.detach().cuda().requires_grad_()
        gw = w.detach().cuda().requires_grad_()
        (x@w).square().mean().backward()
        (gx@gw).square().mean().backward()
        torch.testing.assert_close(gx.grad.cpu(), x.grad, rtol=2e-4, atol=2e-4)
        torch.testing.assert_close(gw.grad.cpu(), w.grad, rtol=2e-4, atol=2e-4)
    try:
        before = telemetry(p)
        # The owner set the fraction before invoking this payload. Never raise it.
        try:
            forbidden = torch.empty(p["allocator_bytes"] + 256*MIB, dtype=torch.uint8, device="cuda")
        except torch.OutOfMemoryError:
            denied.append("single_allocation_above_owner_budget")
        else:
            del forbidden
            raise AssertionError("Owner allocator limit was not enforced")
        torch.cuda.empty_cache()
        recovery = torch.arange(1024, device="cuda", dtype=torch.int64)
        assert recovery.sum().item() == 1023*1024//2, "OOM recovery arithmetic failed"
        del recovery
        n = p["matrix_size"]
        # Warm the same forward/backward paths so persistent library workspaces
        # are measured independently of the payload tensor lifetime.
        wa = torch.randn((n,n), device="cuda")
        wb = torch.randn_like(wa); wc = torch.empty_like(wa)
        wf = torch.full((MIB,), 37, device="cuda", dtype=torch.uint8)
        torch.mm(wa,wb,out=wc); verify_tensors(wa,wb,wc,wf,37,0)
        del wa,wb,wc,wf
        gc.collect(); torch.cuda.empty_cache(); torch.cuda.synchronize()
        framework_baseline = torch.cuda.memory_allocated()
        torch.cuda.reset_peak_memory_stats()
        a = torch.randn((n,n), device="cuda", dtype=torch.float32)
        b = torch.randn((n,n), device="cuda", dtype=torch.float32)
        c = torch.empty_like(a)
        torch.mm(a,b,out=c); torch.cuda.synchronize()
        target = int(p["allocator_bytes"]*.92)
        filler_bytes = target - torch.cuda.memory_allocated()
        assert filler_bytes > 0
        filler = torch.empty(filler_bytes, dtype=torch.uint8, device="cuda")
        owned_refs = [weakref.ref(t) for t in (a,b,c,filler)]
        pattern = 37
        filler.fill_(pattern); torch.cuda.synchronize()
        assert torch.cuda.memory_allocated() >= p["allocator_bytes"]*.90
        try:
            forbidden = torch.empty(512*MIB, dtype=torch.uint8, device="cuda")
        except torch.OutOfMemoryError:
            denied.append("incremental_allocation_above_owner_budget")
        else:
            del forbidden
            raise AssertionError("Incremental budget overflow was accepted")
        torch.cuda.empty_cache()
        start = time.monotonic()
        next_sample = start
        next_check = start
        while time.monotonic()-start < p["seconds"]:
            for _ in range(16):
                torch.mm(a,b,out=c)
            torch.cuda.synchronize()
            iterations += 16
            now = time.monotonic()
            if now >= next_check:
                verify_tensors(a, b, c, filler, pattern, checks)
                pattern = (0, 255, 85, 170)[checks % 4]
                filler.fill_(pattern)
                checks += 1
                next_check = now + 60
            if now >= next_sample:
                t = telemetry(p)
                t.update(elapsed_seconds=now-start, allocated_bytes=torch.cuda.memory_allocated(),
                         reserved_bytes=torch.cuda.memory_reserved(), iterations=iterations)
                samples.append(t)
                print("GPU_SOAK_SAMPLE "+json.dumps(t), flush=True)
                next_sample = now + p["sample_seconds"]
                if t["temperature_c"] >= p["thermal_pause_c"]:
                    pauses += 1
                    time.sleep(1)  # Reduce only this workload; do not change clocks/fans.
        torch.cuda.synchronize()
        elapsed = time.monotonic()-start
        assert elapsed >= p["seconds"] and checks >= max(1,p["seconds"]//65)
        assert torch.cuda.max_memory_allocated() <= p["allocator_bytes"]
        utilization = [s["utilization_percent"] for s in samples[1:]] or [s["utilization_percent"] for s in samples]
        assert max(utilization) >= 80, "GPU load was not established"
        assert statistics.median(utilization) >= 70, "Sustained GPU load was not established"
        report.update(status="PASS", elapsed_seconds=elapsed, iterations=iterations,
                      independent_checks=checks, allocation_denials=denied, thermal_pauses=pauses,
                      samples=samples, before=before,
                      temperature_max_c=max(s["temperature_c"] for s in samples),
                      utilization_median_percent=statistics.median(utilization),
                      peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                      peak_reserved_bytes=torch.cuda.max_memory_reserved(),
                      framework_baseline_bytes=framework_baseline)
        del filler,a,b,c
        gc.collect(); torch.cuda.empty_cache(); torch.cuda.synchronize()
        report["allocated_after_release_bytes"] = torch.cuda.memory_allocated()
        report["payload_refs_released"] = all(ref() is None for ref in owned_refs)
        assert report["payload_refs_released"], "Payload retained tensors"
        assert report["allocated_after_release_bytes"] == framework_baseline, "Allocator grew beyond warmed framework baseline"
        return report
    except BaseException as error:
        report.update(status="FAILED", error=type(error).__name__+": "+str(error),
                      elapsed_seconds=None if start is None else time.monotonic()-start,
                      iterations=iterations, independent_checks=checks,
                      allocation_denials=denied, samples=samples)
        print("GPU_SOAK_FAILURE "+json.dumps(report), flush=True)
        raise


if "OMC_INPUT" in globals():
    OMC_RESULT = run(OMC_INPUT)
