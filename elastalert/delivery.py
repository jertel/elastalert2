"""Delivery outcomes that the runner persists instead of sleeping in a worker."""
import math

from elastalert.util import EAException


class RetryableAlertException(EAException):
    def __init__(self, message, retry_after):
        super().__init__(message)
        self.retry_after = float(retry_after)
        if not math.isfinite(self.retry_after) or self.retry_after <= 0:
            raise ValueError('retry_after must be a finite positive number')


class PermanentAlertException(EAException):
    """Keep the failed delivery for inspection, without automatically retrying it."""
