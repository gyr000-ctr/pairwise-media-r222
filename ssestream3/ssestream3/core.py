"""ssestream3"""

import json


class SseStream3:
    def __init__(self):
        raise NotImplementedError

    def feed(self, chunk):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def cost(self):
        raise NotImplementedError

    def errors(self):
        raise NotImplementedError
