class PingRequest:
    """Minimal Telethon test double used by the offline core test suite."""

    def __init__(self, ping_id):
        self.ping_id = ping_id
