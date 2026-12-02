"""Default SaaS entrypoint. Legacy query and feedback APIs are not exposed."""
from saas.api import app

__all__ = ['app']
