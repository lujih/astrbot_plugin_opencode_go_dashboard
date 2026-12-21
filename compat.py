"""Compatibility helpers for AstrBot's plugin Web API.

This dashboard-only plugin no longer touches provider internals; the only host
API it relies on beyond ``Star``/``filter`` is ``astrbot.api.web`` (available in
AstrBot 4.30+).  Kept in a small module so the import failure mode is explicit.
"""

try:
    from astrbot.api.web import error_response, json_response, request

    WEB_API_AVAILABLE = True
except Exception:  # pragma: no cover - older 4.x without plugin Web API
    error_response = None
    json_response = None
    request = None
    WEB_API_AVAILABLE = False


def unregister_web_apis(context, routes, *, owner=None) -> int:
    """Remove this plugin's routes from the host registry.

    AstrBot replaces same-route entries on re-registration, but does not drop
    routes when a plugin is disabled/uninstalled; removing them here prevents a
    stale bound handler from staying reachable.  When ``owner`` is given, only
    handlers bound to that plugin instance are removed, so a hot-reload
    teardown cannot remove the replacement instance's handlers.  Safe on hosts
    without the registry attribute.
    """
    apis = getattr(context, "registered_web_apis", None)
    if not isinstance(apis, list):
        return 0
    wanted = set(routes)

    def _owned(api) -> bool:
        if not (isinstance(api, tuple) and len(api) >= 1 and api[0] in wanted):
            return False
        if owner is None:
            return True
        handler = api[1] if len(api) > 1 else None
        return getattr(handler, "__self__", None) is owner

    before = len(apis)
    apis[:] = [api for api in apis if not _owned(api)]
    return before - len(apis)
