import re
import sys
import textwrap
import signal
from multiprocessing import Pool
from multiprocessing.pool import ThreadPool
from functools import wraps
from pathlib import Path

import reCBZ.config as config


class MPrunnerInterrupt(KeyboardInterrupt):
    """KeyboardInterrupt gracefully caught in MP_runner, please catch me"""


def tolerate_encoding() -> None:
    """Print '?' instead of crashing if the terminal, or the file we're being
    redirected to, can't represent a character"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')


def shorten(*args, width=None) -> str:
    if width is None: width = config.term_width()
    text = ' '.join(args)
    return textwrap.shorten(text, width=width, placeholder='...')


def mylog(msg:str, progress=False) -> None:
    if config.loglevel == -1:
        return
    elif config.loglevel > 2:
        print(msg, flush=True)
    elif config.loglevel == 2 and not progress:
        print(msg, flush=True)
    elif config.loglevel == 1 and progress:
        msg = '[*] ' + msg
        msg = shorten(msg)
        print(msg, end='\n', flush=True)
    elif config.loglevel == 0 and progress:
        # no newline (i.e. overwrite line)
        # flush last first
        print('[*]'.ljust(config.term_width()), end='\r')
        msg = '[*] ' + msg
        msg = shorten(msg)
        print(msg, end='\r', flush=True)


def natural_key(path) -> tuple:
    """Sort key which places 'Chapter 2' before 'Chapter 10', and 'Chapter 10'
    before 'Chapter 10.5'"""
    # https://stackoverflow.com/a/2669120/
    def split(text):
        return [int(c) if i % 2 else c for i, c in enumerate(re.split('([0-9]+)', text.casefold()))]

    path = Path(path)
    # the extension would otherwise be compared to the .5
    stem = re.sub(r'(\.(cbz|zip|k?epub|cbr|rar|cb7|7z|cbt|tar))+$', '', path.name, flags=re.I)
    if stem == path.name: stem = path.stem
    return [split(part) for part in (*path.parts[:-1], stem)], str(path)


def human_sort(lst) -> list:
    """ Sort the given paths in the way that humans expect."""
    return sorted(lst, key=natural_key)


def human_bytes(b:float) -> str:
    # derived from https://github.com/x4nth055 (MIT)
    suffix = "B"
    FACTOR = 1024
    for unit in ["", "K", "M", "G", "T", "P", "E", "Z"]:
        if b < FACTOR:
            return f"{b:.2f}{unit}{suffix}"
        b /= FACTOR
    return f"{b:.2f}Y{suffix}"


def pct_change(base:float, new:float) -> str:
    diff = new - base
    pct_change = diff / base * 100
    if pct_change >= 0:
        return f"+{pct_change:.2f}%"
    else:
        return f"{pct_change:.2f}%"


def pool_CTRL_C_handler(*args, **kwargs):
    global ctrl_c_entered
    ctrl_c_entered = True


def init_pool(loglevel, ignore_page_err):
    # where processes are spawned instead of forked, they don't inherit config
    config.loglevel = loglevel
    config.ignore_page_err = ignore_page_err
    tolerate_encoding()
    # set global variable for each process in the pool:
    global ctrl_c_entered
    global default_sigint_handler
    ctrl_c_entered = False
    default_sigint_handler = signal.signal(signal.SIGINT, pool_CTRL_C_handler)


def worker_sigint_CTRL_C(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not 'ctrl_c_entered' in globals():
            # init_pool hasn't been called because we're not from mp_pool_manager
            # (i.e. single threaded)
            return func(*args, **kwargs)
        global ctrl_c_entered
        if not ctrl_c_entered: # the default
            signal.signal(signal.SIGINT, default_sigint_handler)
            try:
                return func(*args, **kwargs)
            except KeyboardInterrupt:
                ctrl_c_entered = True
                return KeyboardInterrupt()
            finally:
                signal.signal(signal.SIGINT, pool_CTRL_C_handler)
        else:
            return KeyboardInterrupt()
    return wrapper


def map_workers(func, tasks, multithread=False):
    pcount = min(len(tasks), config.pcount())
    if pcount == 1:
        return list(map(func, tasks)) # callers iterate over this repeatedly
    elif multithread:
        # mourn the day they inevitably condense the parallel modules in
        # python and I have to recall how any of this works
        with ThreadPool(processes=pcount) as Tpool:
            return Tpool.map(func, tasks)
    else:
        with Pool(processes=pcount, initializer=init_pool,
                  initargs=(config.loglevel, config.ignore_page_err)) as MPpool:
            try:
                return MPpool.map(func, tasks)
            except KeyboardInterrupt:
                mylog("MAY YOUR WOES BE MANY")
                MPpool.terminate()
                mylog("AND YOUR DAYS FEW")
                raise MPrunnerInterrupt()
