"""Load the verified SPI display for fresh installs and legacy configs alike."""
from pathlib import Path
import os
import re
import stat
import sys

def start():
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    import config
    selected = Path('/run/argon-lcars-framebuffer')
    meta = selected.lstat()
    if meta.st_uid != 0 or meta.st_mode & 0o022 or not stat.S_ISREG(meta.st_mode):
        raise RuntimeError('Invalid display selection file')
    fb = selected.read_text('ascii').strip()
    if not re.fullmatch('/dev/fb[0-9]{1,2}', fb):
        raise RuntimeError('Missing verified POD framebuffer')
    config.FRAMEBUFFER = fb
    import main
    main.main()

if __name__ == '__main__':
    start()
