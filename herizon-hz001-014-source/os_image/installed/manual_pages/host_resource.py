"""Fixed, pinned native Windows resource sampler for every R3 effect boundary."""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


EXPECTED_HOST_BINDING = {
    "physical_host_name": "MOTHERSHIP",
    "logical_protected_workload": "Haven",
    "resource_policy": "C100_E60_FINITE_COMMIT_LT88",
}
_CONFIG_PATH = Path(__file__).with_name("HOST_BINDING_CONFIG.json")
_PRODUCTION_CONFIG_PATH = Path(__file__).with_name("PRODUCTION_CONFIG_PIN.json")
_CORRECTION_GRANT_PATH = Path(__file__).with_name("HZ01_HOST_BINDING_AND_NAMESPACE_DIAGNOSIS_GRANT.json")
_CORRECTION_GRANT_SHA256 = "89a8486f1d7b6e051272f3600d92420baf8f13c5ca07033073ec01ef3bc8c1eb"
_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_SCRATCH = "/root/herizon-100-sprint-20261009/build-volume-90456/private-tests-iron-hz01-c01-native-delivery"
_PROFILE = "HZ01-R3-NATIVE-DELIVERY-DISPOSABLE"
_MAX_AGE_SECONDS = 30.0
_MAX_NATIVE_WINDOW_SECONDS = 15.0
_GIB = 1024 ** 3


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fixed_config() -> tuple[dict, str, str]:
    raw = _CONFIG_PATH.read_bytes()
    config = json.loads(raw)
    production_config_sha = _sha256(_PRODUCTION_CONFIG_PATH.read_bytes())
    expected = {
        "schema": "herizon.hz01.host-binding-config-r3/v1",
        "host_binding": {
            "physical_host_name": "MOTHERSHIP",
            "logical_protected_workload": "Haven",
            "resource_policy": "C100_E60_FINITE_COMMIT_LT88",
        },
        "production_config_sha256": production_config_sha,
        "correction_grant_sha256": _CORRECTION_GRANT_SHA256,
        "profile": _PROFILE,
        "scratch_path": _SCRATCH,
        "production_authority_relative_path": "authority",
    }
    if config != expected:
        raise ValueError("fixed host-binding configuration mismatch")
    if _sha256(_CORRECTION_GRANT_PATH.read_bytes()) != _CORRECTION_GRANT_SHA256:
        raise ValueError("host-binding correction grant digest mismatch")
    return config, _sha256(raw), production_config_sha


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z", value):
        raise ValueError("native timestamps must use canonical six-fraction UTC form")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    return parsed.astimezone(timezone.utc)


def validate_resource_sample(sample: dict, *, sample_age_seconds: float) -> dict:
    """Validate native Windows timestamps, monotonic freshness, floors, and arithmetic."""
    keys = {
        "physical_host_name", "environment_host_name", "sampling_started_at", "observed_at",
        "sampling_finished_at",
        "c_available_bytes", "e_available_bytes", "free_ram_bytes",
        "commit_total_bytes", "commit_limit_bytes", "free_commit_bytes",
        "commit_percent", "cpu_percent",
    }
    if type(sample) is not dict or set(sample) != keys:
        raise ValueError("native resource collector returned an unexpected schema")
    for key in ("physical_host_name", "environment_host_name"):
        if type(sample[key]) is not str or not sample[key]:
            raise ValueError(f"native {key} must be a nonempty raw string")
    if sample["physical_host_name"].upper() != "MOTHERSHIP":
        raise ValueError("native physical host does not match MOTHERSHIP")
    if sample["environment_host_name"].upper() != sample["physical_host_name"].upper():
        raise ValueError("native CIM and raw COMPUTERNAME identities disagree")
    started = _timestamp(sample["sampling_started_at"])
    observed = _timestamp(sample["observed_at"])
    finished = _timestamp(sample["sampling_finished_at"])
    if not started <= observed <= finished:
        raise ValueError("native Windows resource timestamps are reversed")
    native_duration = (finished - started).total_seconds()
    if not 0 <= native_duration <= _MAX_NATIVE_WINDOW_SECONDS:
        raise ValueError("native Windows resource sampling exceeded its duration bound")
    if (isinstance(sample_age_seconds, bool) or type(sample_age_seconds) not in (int, float)
            or not math.isfinite(sample_age_seconds) or not 0 <= sample_age_seconds <= _MAX_AGE_SECONDS):
        raise ValueError("native resource observation is future-dated or stale by monotonic age")
    byte_fields = ("c_available_bytes", "e_available_bytes", "free_ram_bytes",
                   "commit_total_bytes", "commit_limit_bytes", "free_commit_bytes")
    for key in byte_fields:
        if type(sample[key]) is not int or sample[key] < 0:
            raise ValueError(f"native {key} must be a nonnegative integer")
    floors = (("c_available_bytes", 100 * _GIB), ("e_available_bytes", 60 * _GIB),
              ("free_ram_bytes", 2 * _GIB), ("free_commit_bytes", 4 * _GIB))
    for key, floor in floors:
        if sample[key] < floor:
            raise ValueError(f"native {key} is below its required integer floor")
    if sample["commit_limit_bytes"] <= 0 or sample["commit_total_bytes"] > sample["commit_limit_bytes"]:
        raise ValueError("native commit counters are outside their valid range")
    if sample["free_commit_bytes"] != sample["commit_limit_bytes"] - sample["commit_total_bytes"]:
        raise ValueError("native free-commit arithmetic mismatch")
    commit = sample["commit_percent"]
    cpu = sample["cpu_percent"]
    if isinstance(commit, bool) or type(commit) not in (int, float) or not math.isfinite(commit) or not 0 <= commit < 88:
        raise ValueError("native commit_percent must be finite and in [0, 88)")
    expected_commit = 100.0 * sample["commit_total_bytes"] / sample["commit_limit_bytes"]
    if not math.isclose(float(commit), expected_commit, rel_tol=0.0, abs_tol=0.01):
        raise ValueError("native commit percentage does not match raw counters")
    if isinstance(cpu, bool) or type(cpu) not in (int, float) or not math.isfinite(cpu) or not 0 <= cpu < 90:
        raise ValueError("native cpu_percent must be finite and in [0, 90)")
    return {"observed_at": sample["observed_at"], "age_seconds": float(sample_age_seconds),
            "floors": {k: sample[k] for k, _ in floors},
            "commit_percent": float(commit), "cpu_percent": float(cpu)}


def collect_host_resource() -> dict:
    """Explicitly sample native Windows C/E/RAM/commit/CPU; import is inert."""
    config, host_config_sha, production_config_sha = _fixed_config()
    started_monotonic = time.monotonic()
    script = r"""$ErrorActionPreference='Stop'
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Threading;
public static class HostResourceSampler {
  [StructLayout(LayoutKind.Sequential)] public struct MEMORYSTATUSEX {
    public uint dwLength; public uint dwMemoryLoad; public ulong ullTotalPhys;
    public ulong ullAvailPhys; public ulong ullTotalPageFile; public ulong ullAvailPageFile;
    public ulong ullTotalVirtual; public ulong ullAvailVirtual; public ulong ullAvailExtendedVirtual;
  }
  [StructLayout(LayoutKind.Sequential)] public struct PERFORMANCE_INFORMATION {
    public uint cb; public UIntPtr CommitTotal; public UIntPtr CommitLimit;
    public UIntPtr CommitPeak; public UIntPtr PhysicalTotal; public UIntPtr PhysicalAvailable;
    public UIntPtr SystemCache; public UIntPtr KernelTotal; public UIntPtr KernelPaged;
    public UIntPtr KernelNonpaged; public UIntPtr PageSize; public uint HandleCount;
    public uint ProcessCount; public uint ThreadCount;
  }
  [StructLayout(LayoutKind.Sequential)] public struct FILETIME { public uint low; public uint high; }
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX x);
  [DllImport("psapi.dll", SetLastError=true)] static extern bool GetPerformanceInfo(ref PERFORMANCE_INFORMATION x, uint cb);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool GetSystemTimes(out FILETIME idle, out FILETIME kernel, out FILETIME user);
  static ulong T(FILETIME x) { return ((ulong)x.high << 32) | x.low; }
  static ulong[] CpuTimes() {
    FILETIME i,k,u; if(!GetSystemTimes(out i,out k,out u)) throw new Win32Exception(Marshal.GetLastWin32Error());
    return new ulong[] { T(i),T(k),T(u) };
  }
  public static object[] Collect() {
    MEMORYSTATUSEX m=new MEMORYSTATUSEX(); m.dwLength=(uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
    if(!GlobalMemoryStatusEx(ref m)) throw new Win32Exception(Marshal.GetLastWin32Error());
    PERFORMANCE_INFORMATION p=new PERFORMANCE_INFORMATION(); p.cb=(uint)Marshal.SizeOf(typeof(PERFORMANCE_INFORMATION));
    if(!GetPerformanceInfo(ref p,p.cb) || p.PageSize.ToUInt64()==0 || p.CommitLimit.ToUInt64()==0) throw new Win32Exception(Marshal.GetLastWin32Error());
    ulong committed=checked(p.CommitTotal.ToUInt64()*p.PageSize.ToUInt64());
    ulong limit=checked(p.CommitLimit.ToUInt64()*p.PageSize.ToUInt64());
    ulong[] a=CpuTimes(); Thread.Sleep(250); ulong[] b=CpuTimes();
    ulong idle=b[0]-a[0]; ulong total=checked((b[1]-a[1])+(b[2]-a[2]));
    double cpu=total==0?0.0:100.0*(total-idle)/total;
    if(committed>limit) throw new InvalidOperationException("commit total exceeds limit");
    return new object[] { m.ullAvailPhys,committed,limit,limit-committed,
      100.0*committed/limit,cpu };
  }
}
'@
$inv=[Globalization.CultureInfo]::InvariantCulture
$stamp={param($x) $x.ToString("yyyy-MM-dd'T'HH:mm:ss.ffffff'Z'",$inv)}
$sampling_started_at=&$stamp ([DateTime]::UtcNow)
$s=Get-CimInstance -ClassName Win32_ComputerSystem
$c=Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'"
$e=Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='E:'"
if($null -eq $s -or $null -eq $c -or $null -eq $e){throw 'required native CIM instance missing'}
$v=[HostResourceSampler]::Collect()
$observed_at=&$stamp ([DateTime]::UtcNow)
$sampling_finished_at=&$stamp ([DateTime]::UtcNow)
@{physical_host_name=[string]$s.Name;environment_host_name=[string]$env:COMPUTERNAME;
sampling_started_at=$sampling_started_at;observed_at=$observed_at;sampling_finished_at=$sampling_finished_at;c_available_bytes=[long]$c.FreeSpace;
e_available_bytes=[long]$e.FreeSpace;free_ram_bytes=[long]$v[0];commit_total_bytes=[long]$v[1];
commit_limit_bytes=[long]$v[2];free_commit_bytes=[long]$v[3];commit_percent=[double]$v[4];
cpu_percent=[double]$v[5]}|ConvertTo-Json -Compress
"""
    completed = subprocess.run(
        [_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
        check=True, capture_output=True, text=True, timeout=15,
    )
    try:
        native = json.loads(completed.stdout)
    except Exception as exc:
        raise ValueError("native host resource collector returned invalid JSON") from exc
    finished = time.monotonic()
    age = finished - started_monotonic
    try:
        receipt = validate_resource_sample(native, sample_age_seconds=age)
    except Exception as exc:
        diagnostic = {
            "schema": "herizon.hz01.native-resource-sampler-failure/v1",
            "linux_monotonic_started": started_monotonic,
            "linux_monotonic_finished": finished,
            "linux_monotonic_elapsed_seconds": age,
            "raw_windows_sample": native,
        }
        try:
            diagnostic_bytes = json.dumps(diagnostic, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if len(diagnostic_bytes) <= 4096:
                setattr(exc, "native_resource_diagnostic", diagnostic)
        except (TypeError, ValueError):
            pass
        raise
    return {
        **native,
        "sample_monotonic": started_monotonic,
        "sample_duration_s": age,
        "logical_protected_workload": config["host_binding"]["logical_protected_workload"],
        "resource_policy": config["host_binding"]["resource_policy"],
        "production_config_sha256": production_config_sha,
        "host_binding_config_sha256": host_config_sha,
        "sample_validation": receipt,
    }
