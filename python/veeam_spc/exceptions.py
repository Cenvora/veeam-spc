"""The 0.x exception names, kept for code that imports them from here.

``VeeamAuthenticationError`` and ``VeeamSessionError`` are the 1.x ``AuthError`` and
``SessionError``; both still subclass ``PermissionError``. See ``veeam_spc.errors`` for the rest.
"""

from .errors import AuthError, SessionError, VeeamError

VeeamAuthenticationError = AuthError
VeeamSessionError = SessionError

__all__ = ["VeeamAuthenticationError", "VeeamError", "VeeamSessionError"]
