"""Run training cycles in the background and keep them visible, stoppable and recoverable.

Small cycles run in the calling thread. Once advanced models take part, the
cycle runs in its own low-priority process, so the app stays responsive and a
fault in a modelling library cannot take the app down. Both report through the
job file, and every finished step survives a stop, a crash or a restart.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .database import HistoryRepository
from .self_learning import LearningError, LearningUpdate, SelfLearning
from .training_jobs import HEARTBEAT_LIMIT, Resources, TrainingFile, job_state

STALL_LIMIT = 15 * 60  # seconds without any progress before a worker is ended
_BEAT = 0.5
_REPORT = 0.2
_POLL = 0.2
_THREAD_LIMITS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)

Progress = Callable[[int, int], None]
Stage = Callable[[str], None]
Status = Callable[[dict], None]
Control = Callable[[], str | None]


def _never() -> bool:
    return False


def _ignore(*_) -> None:
    return None


def _memory_mib() -> tuple[float | None, float | None]:
    """Resident memory and high-water mark of the process doing the fitting."""
    if sys.platform == "linux":
        with suppress(OSError, ValueError, KeyError):
            with open("/proc/self/status", encoding="utf-8") as status:
                fields = {key: value for key, _, value in (line.partition(":") for line in status)}
            return tuple(int(fields[key].split()[0]) / 1024 for key in ("VmRSS", "VmHWM"))
    if sys.platform == "darwin":
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            resident = subprocess.check_output(
                ["ps", "-o", "rss=", "-p", str(os.getpid())],
                text=True,
                timeout=1,
            )
            return int(resident.strip()) / 1024, peak
        return None, peak
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("faults", wintypes.DWORD),
                *(
                    (name, ctypes.c_size_t)
                    for name in (
                        "peak",
                        "resident",
                        "pool_peak",
                        "pool",
                        "nonpaged_peak",
                        "nonpaged",
                        "pagefile",
                        "pagefile_peak",
                    )
                ),
            ]

        with suppress(OSError, AttributeError):
            kernel = ctypes.WinDLL("kernel32")
            process = kernel.GetCurrentProcess
            process.restype = wintypes.HANDLE
            info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
            info.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
            values = Counters()
            values.size = ctypes.sizeof(values)
            if info(process(), ctypes.byref(values), values.size):
                return values.resident / 1024**2, values.peak / 1024**2
    return None, None


def _gpu_usage() -> dict:
    options = dict(
        text=True,
        timeout=1.5,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    usage = {}
    with suppress(OSError, ValueError, subprocess.SubprocessError):
        result = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            **options,
        )
        loads = [float(line) for line in result.splitlines() if line.strip().isdigit()]
        if loads:
            usage["gpu_device_percent"] = max(loads)
    with suppress(OSError, ValueError, subprocess.SubprocessError):
        result = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_gpu_memory",
                "--format=csv,noheader,nounits",
            ],
            **options,
        )
        memory = []
        for line in result.splitlines():
            pid, _, mib = (part.strip() for part in line.partition(","))
            if pid == str(os.getpid()) and mib.isdigit():
                memory.append(int(mib))
        if memory:
            usage["gpu_process_mib"] = sum(memory)
    return usage


class _Heartbeat:
    """Keeps a job alive in the job file and notices when it should stop."""

    def __init__(self, file: TrainingFile, key: int, resources: Resources, status: Status):
        self.file, self.key, self.resources, self.status = file, key, resources, status
        self.stopping = threading.Event()
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._sampled = 0.0
        self._clock = None
        self._gpu_at = 0.0
        self._gpu = {}
        self.usage = {}

    def _check(self) -> None:
        moment = time.monotonic()
        if moment - self._sampled >= 1:
            previous = self._clock
            cpu = time.process_time()
            self._clock = moment, cpu
            resident, peak = _memory_mib()
            self.usage = {"ram_mib": resident, "peak_ram_mib": peak, "cpu_seconds": round(cpu, 2)}
            if previous:
                self.usage["cpu_percent"] = round(
                    100 * (cpu - previous[1]) / (moment - previous[0]), 1
                )
            if self.resources.device == "cuda" and moment - self._gpu_at >= 5:
                self._gpu, self._gpu_at = _gpu_usage(), moment
            self.usage.update(self._gpu)
            self.file.update(self.key, usage=self.usage)
            measured_ram = resident if resident is not None else peak
            if (
                self.resources.memory_mib
                and measured_ram
                and measured_ram >= self.resources.memory_mib
            ):
                self.file.request_control("limit", self.key)
            self._sampled = moment
        job = self.file.beat(self.key)
        self.status(job)
        if job["stop_requested"] or job["state"] != "running":
            self.stopping.set()

    def _beat(self) -> None:
        while not self._ended.wait(_BEAT):
            try:
                self._check()
            except sqlite3.Error:  # busy for a moment; the next beat tries again
                continue

    def __enter__(self) -> _Heartbeat:
        self._check()
        self._thread.start()
        return self

    def __exit__(self, *_) -> None:
        self._ended.set()
        self._thread.join()


def perform(
    learning: SelfLearning,
    file: TrainingFile,
    key: int,
    *,
    manual: bool,
    resources: Resources,
    stop: Callable[[], bool] = _never,
    progress: Progress = _ignore,
    stage: Stage = _ignore,
    status: Status = _ignore,
    control: Control = _ignore,
) -> LearningUpdate:
    """Run the cycle of one claimed job in this thread and record how it went."""
    reported = 0.0

    def show(done: int, total: int) -> None:
        nonlocal reported
        if done == total or time.monotonic() - reported >= _REPORT:
            reported = time.monotonic()
            file.update(key, done=done, total=total)
            progress(done, total)

    def name(text: str) -> None:
        file.update(key, stage=text)
        stage(text)

    reported_device = None

    def device(kind: str, note: str = "") -> None:
        nonlocal reported_device
        if (kind, note) != reported_device:
            file.update(key, device=kind, device_note=note)
            reported_device = (kind, note)

    device(
        "cpu", "CUDA unavailable. Using CPU." if resources.gpu and resources.device == "cpu" else ""
    )
    try:
        with _Heartbeat(file, key, resources, status) as heart:

            def interrupted() -> bool:
                action = control() or ("stop" if stop() else None)
                if action:
                    file.request_control(action, key)
                return bool(action) or heart.stopping.is_set()

            update = learning.train(
                manual=manual,
                stop=interrupted,
                progress=show,
                stage=name,
                resources=resources,
                device_update=device,
            )
        heart._sampled = 0
        heart._check()
    except BaseException as exc:
        file.update(key, state="failed", result={"message": str(exc) or type(exc).__name__})
        status(file.job(key))
        raise
    result = file.finish(key, asdict(update))
    status(file.job(key))
    return LearningUpdate(**result)


def work(database: str | Path, key: int) -> None:
    """Entry point of the worker process."""
    if hasattr(os, "nice"):
        with suppress(PermissionError):
            os.nice(10)
    file = TrainingFile(database)
    job = file.job(key)
    file.update(key, pid=os.getpid())
    perform(
        SelfLearning(HistoryRepository(database)),
        file,
        key,
        manual=job["manual"],
        resources=Resources.from_job(job),
    )


class TrainingService:
    """One way to start, follow and stop training for the app, the command line and Phase 4."""

    def __init__(self, repository: HistoryRepository):
        self.repository = repository
        self.learning = SelfLearning(repository)
        self.file = TrainingFile(repository.path)

    def jobs(self, limit: int = 20) -> list[dict]:
        return self.file.jobs(limit)

    def run(
        self,
        *,
        manual: bool = True,
        stop: Callable[[], bool] = _never,
        progress: Progress = _ignore,
        stage: Stage = _ignore,
        resources: Resources | None = None,
        status: Status = _ignore,
        control: Control = _ignore,
        recover: bool = False,
        resume: bool = False,
    ) -> LearningUpdate:
        """Run one cycle and wait for it, or follow the one that is already running.

        With ``manual=False`` nothing is trained unless enough new rounds are stored.
        """
        if not self.repository.path.is_file():
            raise LearningError(f"Database not found: {self.repository.path}")
        resources = resources or Resources(**self.learning.store.resources())
        job, mine = self.file.claim(
            manual=manual,
            resources=resources,
            recover=recover,
            automatic=not manual and not recover,
            resume=resume,
        )
        if not mine:
            state = job_state(job)
            if state not in {"running", "pausing", "stopping", "saving", "limiting"}:
                return LearningUpdate("waiting", f"Training is {state}.")
            return self._follow(job["id"], None, None, stop, progress, stage, status, control)
        key = job["id"]
        manual, resources = job["manual"], Resources.from_job(job)
        try:
            separate = (
                resources.profile in ("light", "advanced", "custom") or self.learning.needs_worker()
            )
        except BaseException as exc:
            self.file.update(key, state="failed", result={"message": str(exc)})
            raise
        if not separate:
            return perform(
                self.learning,
                self.file,
                key,
                manual=manual,
                resources=resources,
                stop=stop,
                progress=progress,
                stage=stage,
                status=status,
                control=control,
            )
        with tempfile.TemporaryFile() as errors:
            try:
                process = self._launch(key, resources, errors)
            except OSError as exc:
                self.file.update(key, state="failed", result={"message": str(exc)})
                raise
            try:
                return self._follow(key, process, errors, stop, progress, stage, status, control)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()

    def _launch(self, key: int, resources: Resources, errors) -> subprocess.Popen:
        command = [sys.executable]
        environment = {**os.environ, **dict.fromkeys(_THREAD_LIMITS, str(resources.threads))}
        if not getattr(sys, "frozen", False):
            command += ["-m", "wingo_ai_research"]
            source = str(Path(__file__).resolve().parents[1])
            known = environment.get("PYTHONPATH")
            environment["PYTHONPATH"] = f"{source}{os.pathsep}{known}" if known else source
        command += ["training-worker", "--db", str(self.repository.path.resolve())]
        command += ["--job", str(key)]
        options = (
            {
                "creationflags": subprocess.CREATE_NO_WINDOW
                | subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.BELOW_NORMAL_PRIORITY_CLASS
            }
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        return subprocess.Popen(
            command,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            **options,
        )

    def _follow(
        self,
        key: int,
        process: subprocess.Popen | None,
        errors,
        stop: Callable[[], bool],
        progress: Progress,
        stage: Stage,
        status: Status,
        control: Control,
    ) -> LearningUpdate:
        seen, changed, asked = None, time.monotonic(), False

        def fail(message: str) -> None:
            if job.get("command") in ("pause", "stop", "shutdown", "limit"):
                self.file.finish(key, asdict(LearningUpdate("interrupted", message)))
            else:
                self.file.update(key, state="failed", command="crash", result={"message": message})

        while True:
            ended = process is not None and process.poll() is not None
            job = self.file.job(key)
            status(job)
            if job["state"] != "running":
                break
            current = (job["stage"], job["done"])
            if current != seen:
                seen, changed = current, time.monotonic()
                stage(job["stage"])
                if job["total"]:
                    progress(job["done"], job["total"])
            if ended:
                errors.seek(0)
                lines = errors.read().decode(errors="replace").strip().splitlines()
                fail(
                    f"The training process ended unexpectedly during: {job['stage']}. "
                    f"{lines[-1] if lines else f'Exit code {process.returncode}.'}"
                )
            elif process is not None and time.monotonic() - changed > STALL_LIMIT:
                process.kill()
                fail(f"Training was ended because this step made no progress: {job['stage']}.")
            elif process is None and _silent(job):
                fail("The other training process stopped responding.")
            action = control() or ("stop" if stop() else None)
            if action and not asked:
                asked = True
                self.file.request_control(action, key)
            try:
                time.sleep(_POLL)
            except KeyboardInterrupt:
                if asked:
                    raise
                asked = True
                self.file.request_stop(key)
        result = job["result"] or {}
        if job["state"] not in {"finished", "paused", "stopped", "recoverable", "limited"}:
            raise LearningError(
                result.get("message", "Training stopped responding; start it again to continue.")
            )
        if not result:
            return LearningUpdate(
                "paused" if job["state"] == "paused" else "interrupted",
                "The worker ended. Saved checkpoints are available.",
            )
        return LearningUpdate(**{**result, "causes": tuple(result["causes"])})


def _silent(job: dict) -> bool:
    return datetime.now(UTC) - datetime.fromisoformat(job["updated_at"]) > HEARTBEAT_LIMIT
