class ClipkitError(Exception):
    """可以直接展示给用户的错误。"""


class BudgetExceeded(ClipkitError):
    """No new paid requests are allowed under the job's current budget."""
