"""Synthetic hardware only. Replace the fixture with vendor discovery and a stable node identity."""
import os

from rm_core import Accelerator


class Provider:
    name = "example-device"

    def discover(self):
        if os.environ.get("AIRM_EXAMPLE_FIXTURE") != "1":
            return []
        return [Accelerator(id=f"example-worker/other:{i}", node="example-worker", vendor="other",
                            model="ExampleV1", memory_kind="hbm", memory_bytes=16 << 30,
                            extra={"source": "simulation"}).validate() for i in range(4)]
