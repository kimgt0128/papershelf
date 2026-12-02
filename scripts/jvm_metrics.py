"""Sample the benchmark JVM through the JDK's local-only Attach/JMX connection."""
import base64
import csv
import os
from pathlib import Path
import select
import subprocess
import sys
import threading
import time


MEMORY = ("heap_used_bytes", "heap_committed_bytes", "heap_max_bytes",
          "nonheap_used_bytes", "nonheap_committed_bytes", "rss_bytes")
INTERVAL_SECONDS = 1


def read_line(probe, timeout):
    if not select.select([probe.stdout], [], [], timeout)[0]:
        raise TimeoutError("Timed out waiting for the local JVM probe")
    line = probe.stdout.readline()
    if not line:
        raise OSError("Local JVM probe disconnected (see its stderr)")
    return line.rstrip("\n").split("\t")


def resident_bytes(pid):
    if sys.platform == "linux":
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
        raise OSError("VmRSS unavailable")
    if sys.platform == "darwin":
        rss = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], timeout=2, text=True)
        return int(rss.strip()) * 1024
    raise OSError("RSS collection supports macOS and Linux")


def summarize(rows, collectors):
    start, end = rows[0], rows[-1]
    memory = {}
    for name in MEMORY:
        seen = [r[name] for r in rows if r.get(name) is not None]
        memory[name] = {"start": start.get(name), "sampledPeak": max(seen, default=None), "end": end.get(name)}

    def delta(field):
        a, b = start.get(field), end.get(field)
        return b - a if a is not None and b is not None and b >= a else None

    gc = {c: {"countDelta": delta("gc_count::" + c),
              "collectionMsDelta": delta("gc_collection_ms::" + c)} for c in collectors}
    return {"sampleCount": len(rows), "failedSamples": sum(bool(r.get("error")) for r in rows),
            "rssMissingSamples": sum(r.get("rss_bytes") is None for r in rows), "memory": memory, "gc": gc}


class JvmMetrics:
    def __init__(self, pid, path):
        self.pid = pid
        self.path = path
        self.stop = threading.Event()
        self.rows = []
        self.probe = None
        self.file = None
        self.disconnected = None
        self.write_error = None

    def __enter__(self):
        try:
            self.file = self.path.open("x", newline="", encoding="utf-8")
            java = Path(os.environ["JAVA_HOME"]) / "bin/java" if "JAVA_HOME" in os.environ else "java"
            self.probe = subprocess.Popen(
                [java, "--add-modules", "jdk.attach", Path(__file__).with_name("JvmMemoryProbe.java"), str(self.pid)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
            pid, started, *names = read_line(self.probe, 30)
            if int(pid) != self.pid:
                raise ValueError("The selected local PID did not match the JVM")
            self.jvm_started = int(started)
            self.collectors = [base64.b64decode(name).decode("utf-8") for name in names]
            self.gc_fields = [field + c for c in self.collectors for field in ("gc_count::", "gc_collection_ms::")]
            self.writer = csv.DictWriter(self.file, fieldnames=[
                "sample_time_unix_ms", "phase", "target_uptime_ms", "process_cpu_ns",
                *MEMORY, *self.gc_fields, "rss_error", "error"])
            self.writer.writeheader()
            self.sample("start")
            if self.disconnected:
                raise OSError(self.disconnected)
            self.thread = threading.Thread(target=self._sample_periodically)
            self.thread.start()
            return self
        except BaseException:
            self.close()
            raise

    def sample(self, phase):
        row = {"phase": phase, "sample_time_unix_ms": time.time_ns() // 1_000_000}
        if not self.disconnected:
            try:
                self.probe.stdin.write("\n")
                self.probe.stdin.flush()
                fields = ["target_uptime_ms", "process_cpu_ns", *MEMORY[:-1], *self.gc_fields]
                values = [int(value) for value in read_line(self.probe, 3)]
                if len(values) != len(fields):
                    raise ValueError("Incomplete JVM snapshot")
                row.update({name: n if n >= 0 else None for name, n in zip(fields, values)})
            except (OSError, ValueError) as error:
                self.disconnected = str(error)
        if self.disconnected:
            row["error"] = self.disconnected
        else:
            try:
                row["rss_bytes"] = resident_bytes(self.pid)
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                row["rss_error"] = str(error)
        self.writer.writerow(row)
        self.file.flush()
        self.rows.append(row)

    def _sample_periodically(self):
        try:
            while not self.stop.wait(INTERVAL_SECONDS):
                self.sample("sample")
        except OSError as error:
            self.write_error = error

    def __exit__(self, *exc):
        try:
            self.stop.set()
            self.thread.join()
            if self.write_error:
                raise self.write_error
            self.sample("end")
        finally:
            self.close()

    def close(self):
        if self.probe:
            try:
                self.probe.stdin.close()
            except BrokenPipeError:
                pass
            try:
                self.probe.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.probe.kill()
                self.probe.wait()
            self.probe.stdout.close()
        if self.file:
            self.file.close()

    def summary(self):
        status = "partial" if any(r.get("error") or r.get("rss_error") for r in self.rows) else "ok"
        return {"pid": self.pid, "status": status, "jvmStartUnixMs": self.jvm_started, "csvFile": self.path.name,
                "sampleIntervalMs": INTERVAL_SECONDS * 1000, **summarize(self.rows, self.collectors)}
