"""Bounded fetch workers for one queue controller (Upwork watch).

Workers only fetch and parse through the site adapter's get(url); the controller alone
claims tasks and writes SQLite. A worker receives its next task only after the preceding
result was committed, keeping telemetry contextual. Pauses between requests belong to the
gateway (and, until it paces, to the adapter): the pool does not wait.
"""

import queue
import threading

from . import telemetry
from .runner import Acquisition, acquire_task


class AdmissionStopped(Exception):
    pass


class FetchPool:
    def __init__(self, workers, get, stop):
        self.inputs = [queue.Queue() for _ in range(workers)]
        self.results = queue.Queue()
        self.threads = []
        self.get = get
        self.stop = stop
        self.parent = telemetry.CURRENT.get()

    def __enter__(self):
        try:
            for index in range(len(self.inputs)):
                thread = threading.Thread(
                    target=self.worker, args=(index,), name=f"fetch-{index+1}"
                )
                thread.start()
                self.threads.append(thread)
        except BaseException as error:
            self.__exit__(type(error), error, None)
            raise
        return self

    def admitted_get(self, url):
        if self.stop.is_set():
            raise AdmissionStopped()
        return self.get(url)

    def worker(self, index):
        with telemetry.parallel_worker(self.parent, f"queue:{index+1}") as observation:
            while True:
                job = self.inputs[index].get()
                if job is None:
                    break
                adapter, task = job
                try:
                    acquired = acquire_task(adapter, self.admitted_get, task)
                except BaseException as error:
                    acquired = Acquisition()
                    acquired.error = error
                self.results.put((index, task, acquired, observation))

    def __exit__(self, *args):
        if args[0] is not None:
            self.stop.set()
        for jobs in self.inputs:
            jobs.put(None)
        for thread in self.threads:
            thread.join()
