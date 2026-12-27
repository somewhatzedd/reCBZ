import re
import tempfile
from pathlib import Path
from uuid import uuid4

__version__ = "0.8.0"
CMDNAME = 'recbz'

MODULE_PATH = Path(__file__).resolve().parent

# whether to print the 'recbz.py' title at the beginning
SHOWTITLE = True

# global UUID for files stored in temp, so we can ensure multiple instances
# created under the same process don't delete cache currently used by another
CACHE_PREFIX:str = f'reCBZCACHE_'
GLOBAL_CACHEDIR = Path(tempfile.gettempdir()) / f'{CACHE_PREFIX}{str(uuid4().hex)}'
# only created once needed, as every worker process also imports this

KEPUB_EPUB = re.compile('^.*(?=\\.kepub\\.epub$)')
