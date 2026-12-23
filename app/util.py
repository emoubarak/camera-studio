from gi.repository import GLib


def post(f, *a):
    """Run once on the main loop, which owns every piece of state."""
    return GLib.idle_add(lambda: f(*a) and None, priority=GLib.PRIORITY_DEFAULT)
