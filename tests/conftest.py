import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

SRC = Path(__file__).resolve().parents[1] / 'src'
IMG_EXTS = ('.jpeg', '.jpg', '.png', '.webp')


def image(fmt='JPEG', size=(60, 80), mode='RGB', color=0) -> bytes:
    buffer = io.BytesIO()
    Image.new('L', size, color).convert(mode).save(buffer, fmt)
    return buffer.getvalue()


def make_archive(path, pages=3, extra=()) -> Path:
    """extra is an iterable of (name, bytes)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w') as archive:
        for i in range(1, pages + 1):
            archive.writestr(f'{i:03}.jpg', image(color=i * 20))
        for name, data in extra:
            archive.writestr(name, data)
    return path


def image_names(path) -> list:
    with zipfile.ZipFile(path) as archive:
        return [n for n in archive.namelist() if n.lower().endswith(IMG_EXTS)]


def shades(path) -> list:
    """Brightness of each page, to tell which page is which"""
    with zipfile.ZipFile(path) as archive:
        return [Image.open(io.BytesIO(archive.read(name))).convert('L').getpixel((5, 5))
                for name in image_names(path)]


def page_size(path) -> tuple:
    with zipfile.ZipFile(path) as archive:
        return Image.open(io.BytesIO(archive.read(image_names(path)[0]))).size


@pytest.fixture
def library(tmp_path):
    path = tmp_path / 'library'
    path.mkdir()
    return path


@pytest.fixture
def cwd(tmp_path):
    path = tmp_path / 'cwd'
    path.mkdir()
    return path


@pytest.fixture
def recbz(tmp_path, cwd):
    """Run the command line program from cwd, separate from the library"""
    temp = tmp_path / 'temp'
    temp.mkdir()

    def run(*args, encoding='utf-8'):
        env = dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING=encoding,
                   TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))
        return subprocess.run([sys.executable, '-m', 'reCBZ', *map(str, args)],
                              cwd=cwd, env=env, capture_output=True, text=True,
                              encoding=encoding, stdin=subprocess.DEVNULL, timeout=120)
    return run
