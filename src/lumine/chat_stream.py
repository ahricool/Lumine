"""Redact credentials split across native Agent response fragments."""

import re

from .resources import private_values, scrub


class StreamFilter:
    """Do not persist or send credentials split across WebSocket frames.

    Keep only bounded lookbehind and incomplete literal prefixes. If a
    credential starts, let the fully scrubbed final answer replace the preview.
    Missing preview frames invalidate the lookbehind on a reconnect.
    """

    def __init__(self):
        self.secrets = private_values()
        self.tail = ""
        self.pending = ""
        self.hidden = False

    def text(self, fragment):
        if self.hidden:
            return ""
        new = self.pending + fragment.replace("\x00", "")
        window = self.tail + new
        if scrub(window, self.secrets) != window or re.search(
            r"(?i)\bsk-|-----BEGIN |(?:api[_-]?key|password|secret|token)[\"']?\s*[:=]|\bbearer\s",
            window,
        ):
            self.hidden = True
            self.pending = self.tail = ""
            return "[已隐藏]"
        # Hold possible prefixes until the next token resolves them.
        length = 0
        for value in self.secrets:
            for i in range(min(len(value) - 1, len(new)), length, -1):
                if new.endswith(value[:i]):
                    length = i
                    break
        cut = len(new) - length
        self.pending = new[cut:]
        self.tail = (self.tail + new[:cut])[-128:]
        return new[:cut]
