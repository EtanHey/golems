"""Stay visible to the first scan after the suite leader receives TERM."""
import os
from pathlib import Path
import signal
import time

if __name__ == '__main__':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ready = Path.home() / 'ready'
    temporary = ready.with_suffix('.new')
    temporary.write_text(str(os.getpid()))
    temporary.rename(ready)
    time.sleep(30)
