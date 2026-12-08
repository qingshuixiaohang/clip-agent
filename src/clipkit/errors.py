class ClipkitError(Exception):
    """可以直接展示给用户的错误。"""


class ProviderError(ClipkitError):
    """A provider failure; only adapters may classify it as temporary."""

    def __init__(self, message: str, *, temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary


class BudgetExceeded(ClipkitError):
    """No new paid requests are allowed under the job's current budget."""

    def __init__(self, message: str, *, reason_code: str = "budget_limit"):
        super().__init__(message)
        self.reason_code = reason_code


class WorkStopped(ClipkitError):
    """A Workbench run is no longer admitting new work."""
