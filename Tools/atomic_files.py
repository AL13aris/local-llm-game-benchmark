"""Retry atomic file replacement when another Windows process holds a file open."""
import logging
import os
import time


def replace_with_retry(source, destination, *, timeout=10.0):
    delay = 0.05
    retries = 0
    original_error = None
    while True:
        try:
            os.replace(source, destination)
        except PermissionError as error:
            now = time.monotonic()
            if original_error is None:
                original_error = error
                deadline = now + timeout
            remaining = deadline - now
            if remaining <= 0:
                logging.warning("Atomic replacement failed after %d retries: %s", retries, destination)
                raise original_error from None
            time.sleep(min(delay, remaining))
            retries += 1
            delay = min(delay * 2, 1.0)
        else:
            if retries:
                logging.warning("Atomic replacement succeeded after %d retries: %s", retries, destination)
            return
