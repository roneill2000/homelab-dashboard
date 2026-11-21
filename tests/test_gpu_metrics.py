import ctypes
import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# pc/gpu_metrics.py lives beside the PC, not in the dashboard module path; load it from the file like the deploy copy.
SPEC = importlib.util.spec_from_file_location('gpu_metrics_pc', str(Path(__file__).resolve().parent.parent / 'pc' / 'gpu_metrics.py'))
g = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(g)


class FakeLib:
    """Stands in for pdh.dll: open/add/collect succeed, and formatted reads are canned by the stub below."""

    def __init__(self):
        self.collect_status = 0

    def PdhOpenQueryW(self, *args):
        return 0

    def PdhAddEnglishCounterW(self, *args):
        # The real call writes a non-null counter handle into the caller's out argument.
        ctypes.cast(args[3], ctypes.POINTER(ctypes.c_void_p))[0] = 0x1000
        return 0

    def PdhCloseQuery(self, *args):
        return 0

    def PdhCollectQueryData(self, *args):
        return self.collect_status


def reader(energy_raw=0, power_mw=0.0):
    """A Rapl whose formatted counter reads return canned values (Linux cannot load pdh.dll, so _get is overridden)."""

    class Stub(g.Rapl):
        def _get(self, handle, fmt, out):
            if fmt == g._PDH_LARGE:
                out.status = 0
                out.value = energy_raw
            else:
                out.status = 0
                out.value = power_mw
            return True

    r = object.__new__(Stub)
    r.lib = FakeLib()
    r.query = r.energy = r.power = ctypes.c_void_p()
    r.reads = 0
    return r


# --- NVML path: a fake nvml.dll whose reads write canned values into the caller's out argument. ---
NVML_NOT_SUPPORTED = 3  # NVML_ERROR_NOT_SUPPORTED


class FakeNvml:
    def __init__(self, pstate=1, reasons_event=0x4, reasons_throttle=None, clock_domains=(0, 1, 2)):
        self.pstate, self.reasons_event, self.reasons_throttle = pstate, reasons_event, reasons_throttle
        self.clock_domains = set(clock_domains)

    @staticmethod
    def _u32(arg, value):
        ctypes.cast(arg, ctypes.POINTER(ctypes.c_uint))[0] = value
        return 0

    def nvmlDeviceGetMemoryInfo(self, handle, out):
        m = ctypes.cast(out, ctypes.POINTER(g._Memory))[0]
        m.total, m.used, m.free = 16303 * 1048576, 14670 * 1048576, 1633 * 1048576
        return 0

    def nvmlDeviceGetUtilizationRates(self, handle, out):
        u = ctypes.cast(out, ctypes.POINTER(g._Util))[0]
        u.gpu, u.memory = 84, 12
        return 0

    def nvmlDeviceGetPowerUsage(self, handle, out):
        return self._u32(out, 152500)          # milliwatts

    def nvmlDeviceGetEnforcedPowerLimit(self, handle, out):
        return self._u32(out, 300000)

    def nvmlDeviceGetTemperature(self, handle, sensor, out):
        return self._u32(out, 55)

    def nvmlDeviceGetFanSpeed(self, handle, out):
        return self._u32(out, 40)

    def nvmlDeviceGetClockInfo(self, handle, clock, out):
        domain = int(clock.value)
        if domain not in self.clock_domains:
            return NVML_NOT_SUPPORTED
        return self._u32(out, {0: 3180, 1: 3180, 2: 16301}[domain])   # NVML reports MHz

    def nvmlDeviceGetCurrPcieLinkGeneration(self, handle, out):
        return self._u32(out, 5)

    def nvmlDeviceGetMaxPcieLinkGeneration(self, handle, out):
        return self._u32(out, 5)

    def nvmlDeviceGetCurrPcieLinkWidth(self, handle, out):
        return self._u32(out, 16)

    def nvmlDeviceGetMaxPcieLinkWidth(self, handle, out):
        return self._u32(out, 16)

    def nvmlDeviceGetPerformanceState(self, handle, out):
        return self._u32(out, self.pstate)

    def nvmlDeviceGetCurrentClocksEventReasons(self, handle, out):
        if self.reasons_event is None:
            raise AttributeError('nvmlDeviceGetCurrentClocksEventReasons')  # not in this nvml.dll
        ctypes.cast(out, ctypes.POINTER(ctypes.c_ulonglong))[0] = self.reasons_event
        return 0

    def nvmlDeviceGetCurrentClocksThrottleReasons(self, handle, out):
        if self.reasons_throttle is None:
            raise AttributeError('nvmlDeviceGetCurrentClocksThrottleReasons')
        ctypes.cast(out, ctypes.POINTER(ctypes.c_ulonglong))[0] = self.reasons_throttle
        return 0


OLD_NVML_SYMBOLS = ('nvmlDeviceGetCurrPcieLinkGeneration', 'nvmlDeviceGetMaxPcieLinkGeneration',
                    'nvmlDeviceGetCurrPcieLinkWidth', 'nvmlDeviceGetMaxPcieLinkWidth',
                    'nvmlDeviceGetPerformanceState', 'nvmlDeviceGetCurrentClocksEventReasons',
                    'nvmlDeviceGetCurrentClocksThrottleReasons')


class MissingSymbolNvml:
    """An nvml.dll from before those calls existed: ctypes raises AttributeError for each missing symbol.
    clock_domains=(0,) is a driver that reports only the graphics clock."""

    missing = frozenset(OLD_NVML_SYMBOLS)

    def __init__(self, clock_domains=(0,)):
        self.inner = FakeNvml(clock_domains=clock_domains)

    def __getattr__(self, name):
        if name in MissingSymbolNvml.missing:
            raise AttributeError(name)
        return getattr(self.inner, name)


def nvml_reader(lib):
    """An Nvml over a fake library, without __init__ (Windows cannot load nvml.dll here)."""
    r = object.__new__(g.Nvml)
    r.lib, r.handle, r.name = lib, ctypes.c_void_p(), 'NVIDIA GeForce RTX 5070 Ti'
    return r


def gpu_body(lib):
    """The exact JSON a GET /gpu answers with this fake NVML, through the real 2 s cache path."""
    with patch.object(g, '_nvml', nvml_reader(lib)), patch.object(g, '_rapl', None):
        g._cache.update(at=0.0, body=b'{}')
        return json.loads(g.snapshot())


NEW_FIELDS = ('pcie_gen', 'pcie_gen_max', 'pcie_width', 'pcie_width_max', 'sm_clock_mhz', 'mem_clock_mhz',
              'pstate', 'clock_reasons')


class NvmlHardwareTests(unittest.TestCase):
    def test_gpu_body_carries_the_hardware_detail(self):
        body = gpu_body(FakeNvml())
        self.assertEqual({k: body[k] for k in NEW_FIELDS},
                         {'pcie_gen': 5, 'pcie_gen_max': 5, 'pcie_width': 16, 'pcie_width_max': 16,
                          'sm_clock_mhz': 3180, 'mem_clock_mhz': 16301, 'pstate': 1, 'clock_reasons': 4})
        self.assertEqual(body['source'], 'nvml')

    def test_the_old_fields_are_unchanged(self):
        body = gpu_body(FakeNvml())
        self.assertEqual(body['name'], 'NVIDIA GeForce RTX 5070 Ti')
        self.assertEqual(body['power_w'], 152.5)
        self.assertEqual(body['power_limit_w'], 300)
        self.assertEqual(body['temperature_c'], 55)
        self.assertEqual(body['utilization_pct'], 84)
        self.assertEqual(body['memory_util_pct'], 12)
        self.assertEqual(body['vram_used_mib'], 14670)
        self.assertEqual(body['vram_total_mib'], 16303)
        self.assertEqual(body['fan_pct'], 40)
        self.assertEqual(body['clock_mhz'], 3180)
        self.assertNotIn('error', body)

    def test_missing_event_reason_symbol_falls_back_to_throttle_reasons(self):
        body = gpu_body(FakeNvml(reasons_event=None, reasons_throttle=0x400))
        self.assertEqual(body['clock_reasons'], 1024)

    def test_nvml_without_the_new_symbols_keeps_the_old_body(self):
        lib = MissingSymbolNvml()
        for name in OLD_NVML_SYMBOLS:
            self.assertRaises(AttributeError, getattr, lib, name)
        body = gpu_body(lib)
        for key in NEW_FIELDS:
            self.assertNotIn(key, body)
        self.assertEqual(body['clock_mhz'], 3180)
        self.assertEqual(body['power_w'], 152.5)
        self.assertNotIn('error', body)

    def test_a_read_the_driver_refuses_is_left_out_not_zero(self):
        lib = FakeNvml(reasons_event=None, reasons_throttle=None, clock_domains=(0,))
        # The PCIe and P-state calls answer NVML_ERROR_NOT_SUPPORTED instead of being missing.
        for name in ('nvmlDeviceGetCurrPcieLinkGeneration', 'nvmlDeviceGetMaxPcieLinkGeneration',
                     'nvmlDeviceGetCurrPcieLinkWidth', 'nvmlDeviceGetMaxPcieLinkWidth', 'nvmlDeviceGetPerformanceState'):
            setattr(lib, name, lambda *args: NVML_NOT_SUPPORTED)
        body = gpu_body(lib)
        for key in NEW_FIELDS:
            self.assertNotIn(key, body)
        self.assertNotIn('error', body)

    def test_nvml_pstate_unknown_is_not_a_performance_state(self):
        self.assertNotIn('pstate', gpu_body(FakeNvml(pstate=32)))  # NVML_PSTATE_UNKNOWN
        self.assertEqual(gpu_body(FakeNvml(pstate=0))['pstate'], 0)

    def test_clock_reason_zero_is_reported(self):
        self.assertEqual(gpu_body(FakeNvml(reasons_event=0, reasons_throttle=0))['clock_reasons'], 0)


# --- nvidia-smi fallback path. ---
SMI_BASE_ROW = 'NVIDIA GeForce RTX 5070 Ti, 152.53, 300.00, 55, 84, 12, 14670, 16303, 40, 3180'
SMI_HW_ROW = SMI_BASE_ROW + ', 5, 5, 16, 16, 3180, 16301, P1, 0x0000000000000400'


class FakeSmi:
    """Stands in for subprocess.run(nvidia-smi ...). hw_supported=False is an nvidia-smi too old for the
    hardware fields: it prints an error instead of a row."""

    def __init__(self, row=SMI_HW_ROW, hw_supported=True):
        self.row, self.hw_supported, self.queries = row, hw_supported, []

    def __call__(self, cmd, *args, **kwargs):
        fields = cmd[1].split('=', 1)[1]
        self.queries.append(fields)
        hw = 'pcie.link.gen.current' in fields
        if hw and not self.hw_supported:  # an old nvidia-smi prints an error, not a row
            return SimpleNamespace(returncode=1, stdout='Invalid value given to --query-gpu:\n')
        return SimpleNamespace(returncode=0, stdout=(self.row if hw else SMI_BASE_ROW) + '\n')


class SmiHardwareTests(unittest.TestCase):
    def run_smi(self, fake):
        with patch.object(g.subprocess, 'run', fake):
            return g.read_smi()

    def test_smi_fallback_reports_the_hardware_fields(self):
        data = self.run_smi(FakeSmi())
        self.assertEqual(data['pcie_gen'], 5)
        self.assertEqual(data['pcie_gen_max'], 5)
        self.assertEqual(data['pcie_width'], 16)
        self.assertEqual(data['pcie_width_max'], 16)
        self.assertEqual(data['sm_clock_mhz'], 3180)
        self.assertEqual(data['mem_clock_mhz'], 16301)
        self.assertEqual(data['pstate'], 1)                    # nvidia-smi prints "P1"
        self.assertEqual(data['clock_reasons'], 1024)          # 0x0000000000000400 -> reliability policy limit
        self.assertEqual(data['clock_mhz'], 3180)

    def test_old_nvidia_smi_falls_back_to_the_fields_it_has(self):
        fake = FakeSmi(hw_supported=False)
        data = self.run_smi(fake)
        self.assertEqual(len(fake.queries), 2)                 # asked once with, once without the new fields
        self.assertNotIn('pcie_gen', data)
        self.assertNotIn('clock_reasons', data)
        self.assertNotIn('pstate', data)
        self.assertEqual(data['power_w'], 152.53)
        self.assertEqual(data['vram_total_mib'], 16303)
        self.assertEqual(data['clock_mhz'], 3180)

    def test_unparseable_extra_columns_are_left_out(self):
        data = self.run_smi(FakeSmi(row='RTX, 152.53, 300.00, 55, 84, 12, 14670, 16303, 40, 3180, N/A, N/A, N/A, N/A, N/A, N/A, N/A, N/A'))
        for key in NEW_FIELDS:
            self.assertNotIn(key, data)
        self.assertEqual(data['power_w'], 152.53)


class RaplTests(unittest.TestCase):
    def test_init_opens_query_and_primes_counters(self):
        with patch.object(g, '_load_pdh', return_value=FakeLib()):
            r = g.Rapl()
        self.assertIsNotNone(r.query)
        self.assertEqual(r.reads, 0)  # the priming collect is not a read

    def test_first_read_gives_energy_but_no_power_average(self):
        r = reader(energy_raw=1000000000, power_mw=11949.0)
        j, w = r.read()
        self.assertAlmostEqual(j, 3.6)
        self.assertIsNone(w)

    def test_second_read_averages_milliwatts(self):
        r = reader(energy_raw=1000000000, power_mw=11949.0)
        r.read()
        j, w = r.read()
        self.assertAlmostEqual(j, 3.6)          # raw x 3.6e-9 -> joules
        self.assertAlmostEqual(w, 11.95)        # the Power counter reports milliwatts

    def test_energy_unit_matches_power_over_a_10s_window(self):
        # The live PC read 12 Nov 2026: raw difference 30,143,556,667 over 10 s and Power 10,850.8 mW
        # (10.85 W) — the exporter's conversions must keep those two agreeing.
        d_joules = 30143556667 * g._ENERGY_JOULES_PER_RAW
        power_w = 10850.77 / 1000
        self.assertLess(abs(d_joules / 10 - power_w) / power_w, 0.05)  # within 5 %
        r = reader(energy_raw=1000000000, power_mw=10850.77)
        r.read()
        j, w = r.read()
        self.assertAlmostEqual(w, 10.85, places=2)
        self.assertAlmostEqual(j, 3.6)

    def test_failed_collection_returns_no_values_not_zeros(self):
        r = reader(energy_raw=1000000000, power_mw=11949.0)
        r.read()
        r.lib.collect_status = 2  # PDH error status
        self.assertEqual(r.read(), (None, None))

    def test_module_loads_without_pdh_on_linux(self):
        self.assertIsNone(g._rapl)  # pdh.dll cannot load here; the endpoint simply omits the cpu fields
        self.assertIsNone(g._nvml)
        self.assertIsNone(g._counters)
        self.assertIsNone(g._installed_memory_mib())   # no kernel32 off Windows


# --- The System card counters (21 Nov 2026): CPU %, RAM, disk read. ---
class StubCounters(g.Counters):
    """A Counters whose formatted reads are canned: % Processor Time, Available MBytes and Disk Read Bytes/sec."""

    def __init__(self, cpu=72.6, avail_mb=1024, disk_bytes=395276315.0, total_mib=32768, disk=True):
        self.lib = FakeLib()
        self.query = ctypes.c_void_p(0x100)
        # distinct, non-null: a NULL counter handle reads as False, and the code must not treat it as 'no counter'
        self.cpu, self.avail = ctypes.c_void_p(1), ctypes.c_void_p(2)
        self.disk = ctypes.c_void_p(3) if disk else None
        self.reads = 0
        self.total_mib = total_mib
        self.values = (cpu, avail_mb, disk_bytes)

    def _get(self, handle, fmt, out):
        cpu, avail, disk = self.values
        if handle is self.cpu:
            out.status, out.value = 0, cpu
        elif handle is self.avail:
            out.status, out.value = 0, avail
        else:
            out.status, out.value = 0, disk
        return True


class CountersTests(unittest.TestCase):
    def test_init_primes_the_query(self):
        with patch.object(g, '_load_pdh', return_value=FakeLib()), patch.object(g, '_installed_memory_mib', return_value=32768):
            c = g.Counters()
        self.assertEqual(c.reads, 0)          # the priming collect is not a read
        self.assertEqual(c.total_mib, 32768)  # 32 GiB, whole MiB

    def test_first_read_has_no_disk_rate_yet(self):
        c = StubCounters()
        cpu, used, total, disk = c.read()
        self.assertEqual(cpu, 72.6)
        self.assertEqual((used, total), (31744, 32768))   # total minus Available MBytes
        self.assertIsNone(disk)                            # a rate counter needs two collects

    def test_second_read_reports_disk_read_in_mb_per_s(self):
        c = StubCounters()
        c.read()
        self.assertEqual(c.read()[3], 395.28)              # 395,276,315 B/s -> 395.28 MB/s

    def test_failed_collection_returns_no_values_not_zeros(self):
        c = StubCounters()
        c.read()
        c.lib.collect_status = 2
        self.assertEqual(c.read(), (None, None, None, None))

    def test_no_total_ram_leaves_used_out(self):
        c = StubCounters(total_mib=None)
        cpu, used, total, disk = c.read()
        self.assertEqual(cpu, 72.6)
        self.assertIsNone(used)
        self.assertIsNone(total)

    def test_a_missing_counter_is_left_out_not_zero(self):
        c = StubCounters(disk=False)
        c.read()
        self.assertEqual(c.read()[3], None)

    def test_used_ram_is_never_negative(self):
        # Available MBytes above the installed total (a counter quirk on a machine with a RAM disk) must not read as
        # negative RAM used.
        self.assertEqual(StubCounters(avail_mb=40000, total_mib=32768).read()[1], 0)

    def test_snapshot_adds_the_system_fields_to_the_gpu_body(self):
        with patch.object(g, '_nvml', nvml_reader(FakeNvml())), patch.object(g, '_rapl', None), \
             patch.object(g, '_counters', StubCounters()):
            g._cache.update(at=0.0, body=b'{}')
            body = json.loads(g.snapshot())
        self.assertEqual(body['cpu_pct'], 72.6)
        self.assertEqual(body['ram_used_mib'], 31744)
        self.assertEqual(body['ram_total_mib'], 32768)
        self.assertNotIn('disk_read_mb', body)     # the first read has no rate yet
        self.assertEqual(body['utilization_pct'], 84)   # the GPU readings are untouched

    def test_snapshot_omits_them_when_pdh_is_unavailable(self):
        with patch.object(g, '_nvml', nvml_reader(FakeNvml())), patch.object(g, '_rapl', None), \
             patch.object(g, '_counters', None):
            g._cache.update(at=0.0, body=b'{}')
            body = json.loads(g.snapshot())
        for key in ('cpu_pct', 'ram_used_mib', 'ram_total_mib', 'disk_read_mb'):
            self.assertNotIn(key, body)


if __name__ == '__main__':
    unittest.main()
