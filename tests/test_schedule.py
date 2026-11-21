import importlib.util
import tempfile
import time
import unittest
from pathlib import Path

import helpers
from cod2minify import schedule
from cod2minify.build import build_clear

HAS_ZSTD = importlib.util.find_spec("zstandard") is not None


def slow_square(x: int, delay: float) -> int:
    time.sleep(delay)
    return x * x


def shout(name: str, data: bytes) -> bytes | None:
    """A stand-in lossy change: upper-case text files."""
    return data.upper() if name.endswith(".txt") else None


class RunnerTest(unittest.TestCase):
    def test_results_come_back_in_order(self):
        tasks = [(1 << 20, slow_square, (i, 0.05 if i % 3 == 0 else 0)) for i in range(12)]
        tasks.insert(5, (None, slow_square, (100, 0)))  # runs here, still in order
        with schedule.Runner(3) as runner:
            results = list(runner.run(tasks))
        self.assertEqual(results, [x * x for _, _, (x, _) in tasks])

    def test_a_task_too_big_for_memory_still_runs(self):
        with schedule.Runner(2) as runner:
            self.assertEqual(list(runner.run([(1 << 60, slow_square, (3, 0)), (1 << 60, slow_square, (4, 0))])), [9, 16])

    def test_runs_one_at_a_time_when_memory_is_full(self):
        real = schedule.available_memory
        schedule.available_memory = lambda: 0
        try:
            with schedule.Runner(3) as runner:
                self.assertEqual(list(runner.run([(1 << 20, slow_square, (i, 0)) for i in range(5)])), [0, 1, 4, 9, 16])
        finally:
            schedule.available_memory = real

    def test_available_memory(self):
        free = schedule.available_memory()
        self.assertTrue(free is None or free > 0)


class ParallelBuildTest(unittest.TestCase):
    def test_same_archives_with_any_number_of_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            files = {f"keep/{i}.txt": f"file {i} ".encode() * (50 + i * 37) for i in range(40)}
            files.update({f"keep/{i}.bin": bytes(range(256)) * (i + 1) for i in range(10)})
            files["drop/me.bin"] = b"x" * 5000
            archive = helpers.make_archive(root / "src", "iw_00.iwd", files)
            keep = {n for n in files if n.startswith("keep/")}
            profile = "zstd" if HAS_ZSTD else None
            build_clear([archive], root / "one", keep, profile=profile, modify=shout, jobs=1)
            build_clear([archive], root / "four", keep, profile=profile, modify=shout, jobs=4)
            self.assertEqual((root / "one" / "iw_00.iwd").read_bytes(), (root / "four" / "iw_00.iwd").read_bytes())
