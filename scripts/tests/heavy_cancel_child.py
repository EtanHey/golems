"""Stay visible to the first scan after the suite leader receives TERM."""
import os
from pathlib import Path
import signal
import time

if __name__ == '__main__':
    # The first TERM goes to the whole group. The next one comes only from a runner that knows this process.
    signal.signal(signal.SIGTERM, lambda *_: signal.signal(signal.SIGTERM, signal.SIG_DFL))
    ready = Path.home() / 'ready'
    temporary = ready.with_suffix('.new')
    temporary.write_text(str(os.getpid()))
    temporary.rename(ready)
    time.sleep(30)
