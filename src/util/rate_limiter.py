# SLIDING WINDOW RATE LIMITER
import time 
import threading
from collections import deque
class rate_limiter:
    def __init__(self,window_size,max_request):
        self.window_size = window_size
        self.max_request = max_request
        self.requests = deque()
        self.cooldown_until = 0
        self.lock = threading.Lock()

    def allow_request(self):
        # we lock as processing is threadpool 
        with self.lock:
            time_now = time.time()
            # Still cooldown
            if time_now  < self.cooldown_until:
                return False

            while self.requests and self.requests[0] <= time_now - self.window_size:
                self.requests.popleft()

            if len(self.requests) < self.max_request:
                self.requests.append(time_now)
                return True

            return False

    def cooldown(self,seconds):
        with self.lock:
            self.cooldown_until = max(self.cooldown_until,time.time() + seconds)


            

    

