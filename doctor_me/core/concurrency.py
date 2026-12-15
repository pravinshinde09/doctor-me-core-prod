"""Run independent I/O calls (Firestore reads) at the same time.

Each Firestore read is a network round trip; running a request's independent
reads one after another made the chat and analysis wait for the sum of them.
"""
from concurrent.futures import ThreadPoolExecutor


def run_parallel(*calls):
    """Call each zero-argument function concurrently and return their results
    in the same order. The first exception raised by any call is re-raised.

    A fresh executor per call keeps nested use (a parallel step inside another)
    free of pool-exhaustion deadlocks; thread start-up is negligible next to a
    network round trip.
    """
    if len(calls) <= 1:
        return [call() for call in calls]
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(call) for call in calls]
        return [future.result() for future in futures]
