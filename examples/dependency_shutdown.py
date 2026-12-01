#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "pykka",
# ]
# ///
"""Order a shutdown by actor dependencies instead of by start order."""

import threading
import time

import pykka


class Service(pykka.ThreadingActor):
    """A worker that may consult a dependee from its ``on_stop()`` hook."""

    def __init__(
        self,
        name: str,
        dependee: pykka.ActorRef["Service"] | None = None,
        gate: threading.Event | None = None,
        stopped: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self.name = name
        self.dependee = dependee
        self.gate = gate
        self.stopped = stopped

    def on_receive(self, message: object) -> object:
        if message == "ping":
            return f"{self.name} answers ping"
        return None

    def on_stop(self) -> None:
        print(f"Stopping {self.name}...")
        if self.dependee is not None:
            print(f"  {self.name} asks {self.dependee.ask('ping')}")
        if self.gate is not None:
            # Pretend this consumer needs a while to finish its cleanup.
            self.gate.wait(5)
        time.sleep(0.2)
        print(f"Stopped {self.name}")
        if self.stopped is not None:
            self.stopped.set()


def main() -> None:
    # B is registered last, so the default LIFO shutdown would stop B first and
    # break A's and C's ``ask()`` calls from their ``on_stop()`` hooks.
    a_stopped = threading.Event()
    b = Service.start("B")
    a = Service.start("A", dependee=b, stopped=a_stopped)
    c_gate = threading.Event()
    c = Service.start("C", dependee=b, gate=c_gate)

    print(
        "Registered order:",
        [ref.actor_class.__name__ for ref in pykka.ActorRegistry.get_all()],
    )
    print()

    result: list[pykka.ActorRegistryStopResult] = []

    def stop() -> None:
        result.append(
            pykka.ActorRegistry.stop_all(
                dependencies=[(a, b), (c, b)],
                timeout=5,
            )
        )

    thread = threading.Thread(target=stop)
    thread.start()

    # While A is done and C is still stopping, B must still answer.
    a_stopped.wait(5)
    print()
    print("A has stopped, C is still stopping, B answers:", b.ask("ping"))
    print()

    # Let C finish, which then lets B stop.
    c_gate.set()
    thread.join()

    print()
    print("Shutdown result:", result[0])
    print("Registry after shutdown:", pykka.ActorRegistry.get_all())


if __name__ == "__main__":
    main()
