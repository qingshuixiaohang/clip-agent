class ClipkitError(Exception):
    """可以直接展示给用户的错误。"""


class BudgetExceeded(ClipkitError):
    """Configured budget or its authorization threshold stopped a request."""
