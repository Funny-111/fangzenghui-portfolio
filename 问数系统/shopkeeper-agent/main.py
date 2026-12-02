"""SaaS is the default entrypoint; legacy anonymous APIs are not mounted."""
from saas_main import app

__all__ = ['app']
