"""Bound landscape setup; report explicit UE memory errors separately from VRAM pressure."""
import pathlib
import re
import shutil
import subprocess
import time

LANDSCAPE_SKIP_STATUSES = frozenset({
    'SkippedLandscapeVRAM', 'SkippedLandscapeVRAMPressure', 'SkippedLandscapeLoadTimeout'})

# A texture streaming pool warning alone does not prove that device VRAM is exhausted.
MEMORY_ERROR = re.compile(
    r'out of video memory|video memory has been exhausted|'
    r'(?:DXGI_ERROR_OUT_OF_MEMORY|VK_ERROR_OUT_OF_DEVICE_MEMORY)|'
    r'D3D12.{0,100}E_OUTOFMEMORY|'
    r'(?:D3D12|Vulkan|CUDA).{0,100}out of (?:device |video )?memory', re.I)


def read_gpu_memory():
    executable = shutil.which('nvidia-smi')
    if not executable:
        return None
    try:
        result = subprocess.run([executable,
            '--query-gpu=uuid,memory.used,memory.total', '--format=csv,noheader,nounits'],
            capture_output=True, text=True, timeout=2, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        devices = []
        for line in result.stdout.splitlines():
            uuid, used, total = (part.strip() for part in line.split(','))
            used, total = float(used), float(total)
            if not 0 <= used <= total or total <= 0:
                return None
            devices.append(dict(uuid=uuid, used_mib=used, total_mib=total))
        # Without a confirmed adapter mapping, do not attribute another GPU's usage to UE.
        return devices[0] if len(devices) == 1 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class LandscapeGuard:
    def __init__(self, directory, settings):
        self.directory = pathlib.Path(directory)
        self.settings = settings
        self.offsets = {}
        self.pending = {}
        self.last_poll = None
        self.pressure_since = None
        self.samples = []

    def check(self):
        now = time.monotonic()
        for name in ('engine.log', 'engine.console.log', 'console.log'):
            path = self.directory / name
            try:
                with path.open('rb') as stream:
                    stream.seek(self.offsets.get(name, 0))
                    content = stream.read(262144)
                    self.offsets[name] = stream.tell()
            except OSError:
                continue
            text = self.pending.get(name, '') + content.decode('utf-8', errors='replace')
            match = MEMORY_ERROR.search(text)
            self.pending[name] = text[-512:]
            if match:
                evidence = dict(source=name, message=text[max(0,match.start()-100):match.end()+300])
                self.fail('SkippedLandscapeVRAM', 'UE reported video/device memory exhaustion', evidence)
        if self.last_poll is not None and now-self.last_poll < 1:
            return
        self.last_poll = now
        device = read_gpu_memory()
        if device is None:
            self.pressure_since = None
            self.samples = []
            return
        if (self.directory/'load/READY').exists():
            return
        ratio = device['used_mib']/device['total_mib']
        if ratio >= self.settings.get('vramPressureRatio', .98):
            if self.pressure_since is None:
                self.pressure_since = now
            self.samples.append(dict(device, monotonic_s=now))
            if now-self.pressure_since >= self.settings.get('vramPressureSeconds', 5):
                self.fail('SkippedLandscapeVRAMPressure',
                    'Landscape not ready while single-device VRAM usage remained at or above threshold; pressure observation, not proven allocation failure',
                    dict(threshold_ratio=self.settings.get('vramPressureRatio', .98),
                         observed_seconds=now-self.pressure_since, samples=self.samples))
        else:
            self.pressure_since = None
            self.samples = []

    def fail(self, status, detail, evidence):
        import run_all_models as base
        base.save_json(self.directory/'landscape_skip.json',
            dict(status=status, detail=detail, evidence=evidence, utc=base.utc(), no_llm_requests=True))
        raise base.ModelProblem(status, detail)


def mark_skipped(entry, error, count):
    import run_all_models as base
    entry.update(status=error.status, detail=str(error), ended_utc=base.utc(),
                 sent=0, succeeded=0, not_run=count, warmups=0, probes=0)


def apply_preflight_skips(models, result, count):
    skipped = {c['id']:c for c in result.get('landscapes', [])
               if c.get('status') in LANDSCAPE_SKIP_STATUSES}
    for model in models:
        for condition in model['conditions']:
            source = skipped.get(condition['id'])
            if source:
                import run_all_models as base
                mark_skipped(condition, base.ModelProblem(source['status'], source['detail']), count)
                condition['skip_scope'] = 'common_ue_only_preflight'
                condition['landscape_skip'] = source.get('landscape_skip')
